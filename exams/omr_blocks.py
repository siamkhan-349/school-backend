"""OMR block layout: the single source of truth for how a sheet is divided.

A template's ``rows`` value caps how many questions fit in one printed block.
A subject with more questions than that is split across as many blocks as it
needs, so a 30-question subject on a 15-row sheet becomes two blocks. Question
numbers run continuously across the whole sheet, which is what the printed
bubbles carry.

Both the student's filled sheet and the answer key use the same shape::

    {
      "answer_name": "scan_00001_result.json",
      "exam_id": "omr_ba24877ee4",
      "roll": 123456,
      "set": "A",
      "answer_block": {
        "multiple_answer": "yes",
        "block_1": {"subject": "Bangla", "answer": ["4", "2", "1"]},
        "block_2": {"subject": "English", "answer": ["2", "", "1"]},
      },
    }

Inside a block, ``answer[i]`` is question ``i + 1`` of that block. A question
nobody filled keeps its slot as ``""`` so the index always lines up with the
printed sheet, and several bubbles on one question are written ``"2-4"``.

Blocks are identified by their ``block_N`` key, never by subject name, because
one subject can legitimately own several blocks.
"""

# Pure module on purpose: it must stay importable without Django so the grading
# helpers in enrichment.py can use it without a circular import.
BLOCK_PREFIX = "block_"


def to_number(value, default=0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def block_key(index):
    """The storage key for the ``index``-th block (0-based)."""
    return f"{BLOCK_PREFIX}{index + 1}"


def _unique(values):
    seen = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return sorted(seen)


def parse_option_value(value):
    """Read one cell of an ``answer`` array into a list of option values.

    Accepts every shape a hand-edited payload or a scanner can produce: ``""``,
    ``None``, ``"2"``, ``"2-4"``, ``2``, or a list of either. An empty cell
    yields ``[]``, which is what "the student left this blank" means.
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            parts.extend(parse_option_value(item))
        return _unique(parts)
    text = str(value).strip()
    if not text:
        return []
    # "2-4" and "2,4" both mean bubbles 2 and 4.
    return _unique(chunk.strip() for chunk in text.replace(",", "-").split("-"))


def block_chunk_sizes(total_questions, rows):
    """How many blocks a subject needs, and how many questions each one holds.

    ``rows`` of zero or less means the template never set a block height, so the
    subject stays in a single block however long it is.
    """
    total = int(to_number(total_questions))
    if total <= 0:
        return []
    per_block = int(to_number(rows))
    if per_block <= 0:
        return [total]
    sizes = []
    remaining = total
    while remaining > 0:
        size = min(remaining, per_block)
        sizes.append(size)
        remaining -= size
    return sizes


def _exam_rows(exam):
    """The block height for this exam: top-level value, else any subject's copy.

    ``rows`` is a template-level setting, but the exam snapshots it per subject
    as well. A subject that carries its own value wins, so one exam can hold
    subjects laid out at different heights.
    """
    top = int(to_number(exam.get("rows")))
    if top > 0:
        return top
    raw = exam.get("subjects")
    if isinstance(raw, list):
        for subject in raw:
            value = int(to_number(subject.get("rows")))
            if value > 0:
                return value
    return 0


def exam_allows_multiple(exam):
    """Whether a question may carry more than one correct bubble.

    Read from the template snapshot the exam took when it was created, so a
    later template edit cannot change how an old paper was graded.
    """
    raw = exam.get("subjects")
    if isinstance(raw, list) and raw:
        for subject in raw:
            if subject.get("multiple") is not None:
                return bool(subject.get("multiple"))
    return bool(exam.get("multiple"))


def multiple_answer_label(exam):
    return "yes" if exam_allows_multiple(exam) else "no"


def template_option_labels(template):
    """The letters a template's bubbles carry, read the same way everywhere.

    Stored labels win: a template holding as many non-empty labels as it has
    bubbles per row is describing its own paper. Anything else — a legacy row with
    none, a short list, one with a blank in it — falls back to A, B, C for as many
    bubbles as there are, because the paper was printed with one letter per bubble
    and there is no other set of letters it could have been printed with.

    Read by the serializer the admin form is drawn from, by the exam's own subject
    snapshot, and by the layout the paper is drawn and graded from. They have to be
    one reading: if the form shows four bubbles A-D while the layout knows two, a
    correction is checked against letters nobody can see and is refused as
    impossible.
    """
    per_row = int(to_number(getattr(template, "options_per_row", 0)))
    stored = getattr(template, "option_labels", None)
    stored = stored if isinstance(stored, list) else []
    stored = [str(label).strip() for label in stored]
    if per_row > 0 and len(stored) == per_row and all(stored):
        return stored
    return [chr(ord("A") + i) for i in range(per_row)]


def omr_blocks(exam):
    """Lay an exam out as an ordered list of blocks.

    Each block carries the global question number it starts at (``start``) and
    how many questions it holds (``count``), so every consumer — grading, the
    answer key, the sheet preview — numbers the sheet the same way.

    A block's starting number is whatever the admin typed, printed and graded
    alike. Deriving the visualisation and the marks from the same field is
    deliberate: if the two read different sources a hand-edited start number
    would print one number and grade another.

    A subject longer than the template's ``rows`` spills into sub-blocks, and
    each sub-block declares its own start. A subject that leaves its start blank
    carries on from where the previous block ended, so a sheet numbered
    straight through needs no numbers typed at all.

    ``exam`` has to be the enriched dict from ``frontend_views.exam_dict_of``,
    not the model. A model's own ``subjects`` carry no ``rows``/``multiple``,
    so laying them out would silently pick the wrong block height.
    """
    if not isinstance(exam, dict):
        raise TypeError(
            "omr_blocks() needs the exam dict from exam_dict_of(), not a %s"
            % type(exam).__name__
        )
    default_rows = _exam_rows(exam)
    default_per_mcq = to_number(exam.get("perMcqMarks"))
    default_negative = to_number(exam.get("perMcqNegativeMarks"))
    default_option_labels = exam.get("optionLabels")
    default_options_per_row = int(to_number(exam.get("optionsPerRow")))
    raw = exam.get("subjects")
    if not isinstance(raw, list):
        raw = []
    # A subject list is optional. An exam that only knows a total question count
    # is treated as one unnamed subject so it still lays out, instead of the
    # count being read but never printed.
    if not raw:
        fallback_total = int(to_number(exam.get("totalQuestions")))
        if fallback_total > 0:
            raw = [{"subject": str(exam.get("subject") or ""), "totalQuestions": fallback_total}]

    blocks = []
    next_question = 1

    def resolve_start(declared, cursor):
        """Where a block begins.

        A number the admin typed is the question number printed on that block,
        so it is taken at face value -- that is the whole point of the field, and
        silently sliding it forward would make it useless. Only a blank or zero
        means "no opinion", and then the block simply carries on from where the
        previous one ended.
        """
        if isinstance(declared, (list, tuple)):
            declared = declared[0] if declared else None
        if declared in (None, "", 0, "0"):
            return cursor
        start = int(to_number(declared))
        return start if start > 0 else cursor

    def append_single_block(subject_name, total, start, template):
        per_mcq = to_number(template.get("perMcqMarks")) or default_per_mcq
        negative = (
            to_number(template.get("negativeMark"))
            if template.get("negativeMark") is not None
            else default_negative
        )
        options_per_row = int(to_number(template.get("optionsPerRow"))) or default_options_per_row
        option_labels = template.get("optionLabels")
        if not isinstance(option_labels, list) or not option_labels:
            option_labels = default_option_labels if isinstance(default_option_labels, list) else []
        blocks.append(
            {
                "key": block_key(len(blocks)),
                "index": len(blocks),
                "subject": subject_name,
                "subjectBlockIndex": 0,
                "start": start,
                "offset": start - 1,
                "count": total,
                "end": start + total - 1,
                "perMcqMarks": per_mcq,
                "negativeMark": negative,
                "multiple": bool(template.get("multiple"))
                if template.get("multiple") is not None
                else bool(exam.get("multiple")),
                "passMode": "combined" if template.get("passMode") == "combined" else "separate",
                "passMarks": to_number(template.get("passMarks")),
                "writtenFullMarks": to_number(template.get("writtenFullMarks")),
                "writtenPassMarks": to_number(template.get("writtenPassMarks")),
                "optionsPerRow": options_per_row,
                "optionLabels": [str(label) for label in option_labels],
            }
        )

    for subject in raw:
        subject_name = str(subject.get("subject") or "")
        total = int(to_number(subject.get("totalQuestions")))
        if total <= 0:
            continue
        subject_rows = int(to_number(subject.get("rows"))) or default_rows
        sizes = block_chunk_sizes(total, subject_rows)
        # The main block starts where the subject says. A subject too long for
        # one block spills into sub-blocks, and each of those carries its own
        # starting number -- that is the only thing a sub-block needs, the
        # question count comes from the main subject. A sub-block left blank
        # carries on from the block above it instead.
        declared_sub_starts = subject.get("subBlockStarts")
        if not isinstance(declared_sub_starts, (list, tuple)):
            declared_sub_starts = []
        start = resolve_start(subject.get("startingNumber"), next_question)
        for subject_block_index, size in enumerate(sizes):
            if subject_block_index == 0:
                block_start = start
            else:
                offset = subject_block_index - 1
                declared = (
                    declared_sub_starts[offset]
                    if offset < len(declared_sub_starts)
                    else None
                )
                block_start = resolve_start(declared, next_question)
            template = dict(subject)
            template["totalQuestions"] = size
            append_single_block(subject_name, size, block_start, template)
            blocks[-1]["subjectBlockIndex"] = subject_block_index
            next_question = block_start + size

    return blocks


def omr_subjects_of(blocks):
    """Group blocks by subject, keeping the order the subjects appear in.

    One subject split over several blocks is a single subject as far as marks
    are concerned, so the UI and the result sheet must add its blocks back
    together.
    """
    groups = []
    index_of = {}
    for block in blocks:
        name = block["subject"]
        if name not in index_of:
            index_of[name] = len(groups)
            groups.append(
                {
                    "subject": name,
                    "blockKeys": [],
                    "start": block["start"],
                    "end": block["end"],
                    "totalQuestions": 0,
                }
            )
        group = groups[index_of[name]]
        group["blockKeys"].append(block["key"])
        group["start"] = min(group["start"], block["start"])
        group["end"] = max(group["end"], block["end"])
        group["totalQuestions"] += block["count"]
    return groups


# The scanner names a paper set with a letter; the exam stores it as a number.
# Both spellings are accepted so a set cannot be lost to a naming difference.
SET_LETTERS = {"A": "1", "B": "2", "C": "3", "D": "4"}
SET_NUMBERS = {number: letter for letter, number in SET_LETTERS.items()}


def normalise_set(value):
    """The exam's own spelling of a set, or an empty string when unusable.

    Returns ``""`` for a set that was never filled up, which is what the caller
    checks before grading. Lives here rather than in the scanning view because
    the refused-sheet page has to read a set the same way the scanner wrote it,
    and the scanner's view already imports this module's siblings.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    upper = text.upper()
    if upper in SET_LETTERS:
        return SET_LETTERS[upper]
    if text in SET_NUMBERS:
        return text
    return ""


def block_keys(blocks):
    return [block["key"] for block in blocks]


def blocks_of_subjects(blocks, subjects):
    """Every block belonging to the named subjects.

    A subject split over several blocks has to be named by subject, not by a
    single key, or half of it would be left behind as stale data.
    """
    if isinstance(subjects, str):
        subjects = [subjects]
    wanted = {str(name) for name in (subjects or []) if str(name or "").strip()}
    if not wanted:
        return []
    return [block["key"] for block in blocks if block["subject"] in wanted]


def _block_answers(block, answers_by_index):
    """One block's stored array, padding blanks so the indices match the sheet."""
    cells = []
    for index in range(block["count"]):
        cells.append("-".join(sorted(answers_by_index.get(index) or [])))
    return {"subject": block["subject"], "answer": cells}


def _container_blocks(blocks, answers_by_key):
    """Fill every block's array, padding short input so the indices line up."""
    container = {}
    for block in blocks:
        answers = []
        for index in range(block["count"]):
            options = sorted(answers_by_key.get(block["start"] + index) or [])
            answers.append("-".join(options))
        container[block["key"]] = {"subject": block["subject"], "answer": answers}
    return container


def build_answer_blocks(exam, answers, meta=None):
    """Build the full stored object for a student's filled sheet.

    ``answers`` is keyed by global question number. Questions the student left
    blank are written as ``""`` rather than dropped, so the saved sheet still
    lines up with the printed one question for question.
    """
    blocks = omr_blocks(exam)
    by_number = {}
    for question, options in (answers or {}).items():
        parsed = parse_option_value(options)
        if parsed:
            by_number[int(to_number(question))] = parsed
    meta = meta or {}
    return {
        "answer_name": str(meta.get("answer_name") or ""),
        "exam_id": str(meta.get("exam_id") or ""),
        "roll": meta.get("roll") if meta.get("roll") is not None else None,
        "set": str(meta.get("set") if meta.get("set") is not None else ""),
        "answer_block": {
            "multiple_answer": multiple_answer_label(exam),
            **_container_blocks(blocks, by_number),
        },
    }


def flatten_answer_blocks(exam, value):
    """Read a stored sheet back into ``({question: [options]}, meta)``.

    Answers past the end of a block are ignored, and a block whose subject no
    longer matches the exam is skipped rather than graded against the wrong
    key — a stale sheet then reads as unanswered instead of quietly scoring
    against a neighbour's answers.
    """
    blocks = omr_blocks(exam)
    by_key = {block["key"]: block for block in blocks}
    answers = {}
    meta = {"answer_name": "", "exam_id": "", "roll": None, "set": "", "multiple_answer": "no"}
    if not isinstance(value, dict):
        return answers, meta
    meta["answer_name"] = str(value.get("answer_name") or "")
    meta["exam_id"] = str(value.get("exam_id") or "")
    meta["roll"] = value.get("roll")
    meta["set"] = str(value.get("set") if value.get("set") is not None else "")
    container = value.get("answer_block")
    if not isinstance(container, dict):
        return answers, meta
    meta["multiple_answer"] = str(container.get("multiple_answer") or "no")
    for key, block in by_key.items():
        raw = container.get(key)
        if not isinstance(raw, dict):
            continue
        if str(raw.get("subject") or block["subject"]) != block["subject"]:
            continue
        cells = raw.get("answer")
        if not isinstance(cells, list):
            continue
        for index in range(block["count"]):
            options = parse_option_value(cells[index] if index < len(cells) else None)
            if options:
                answers[block["start"] + index] = options
    return answers, meta


def rebuild_edited_blocks(exam, raw_answers, edited_keys, meta=None):
    """Rebuild a stored sheet, rewriting only the blocks that were just edited.

    The client sends a whole sheet, but on a paper where subjects reuse question
    numbers — every subject restarting at 1, as omt_007 does — a round trip
    through question numbers cannot tell the subjects apart. Reading the sheet
    into ``{question: options}`` and writing it back out therefore stamps the last
    block's answers onto every other block that shares those numbers, which is how
    saving Bangla came to fill in English, General Knowledge and Elective English
    too.

    So the untouched blocks are carried across from the sheet as it arrived,
    block by block, and only the ones being saved are rebuilt from the answers.
    """
    blocks = omr_blocks(exam)
    by_key = {block["key"]: block for block in blocks}
    meta = meta or {}

    incoming = raw_answers if isinstance(raw_answers, dict) else {}
    previous = incoming.get("answer_block")
    if not isinstance(previous, dict):
        previous = {}

    # On a paper where subjects reuse question numbers, reading the sheet into
    # ``{question: options}`` and rebuilding from that map cannot tell the blocks
    # apart: every block that shares those numbers ends up with the same answers.
    # So each block is read from its own stored array, which is unambiguous, and
    # nothing is reconstructed from question numbers at all.
    wanted = set(edited_keys or [])
    container = {
        "multiple_answer": multiple_answer_label(exam),
    }
    for block in blocks:
        kept = previous.get(block["key"])
        is_kept = (
            isinstance(kept, dict)
            and str(kept.get("subject") or block["subject"]) == block["subject"]
        )
        if block["key"] in wanted:
            cells = list(kept.get("answer") or []) if is_kept else []
            # Pad to the block's length so a short or missing array is safe.
            cells = (cells + [""] * block["count"])[: block["count"]]
            container[block["key"]] = {"subject": block["subject"], "answer": cells}
        elif is_kept:
            # Not edited on this save, so carry it across exactly as stored.
            container[block["key"]] = {
                "subject": block["subject"],
                "answer": list(kept.get("answer") or [])[: block["count"]],
            }

    return {
        "answer_name": str(meta.get("answer_name") or incoming.get("answer_name") or ""),
        "exam_id": str(meta.get("exam_id") or ""),
        "roll": meta.get("roll") if meta.get("roll") is not None else incoming.get("roll"),
        "set": str(meta.get("set") if meta.get("set") is not None else incoming.get("set") or ""),
        "answer_block": container,
    }


def build_key_blocks(exam, answers):
    """Build the stored answer key for one set, in the same block shape."""
    blocks = omr_blocks(exam)
    by_number = {}
    for question, options in (answers or {}).items():
        parsed = parse_option_value(options)
        if parsed:
            by_number[int(to_number(question))] = parsed
    return {
        "multiple_answer": multiple_answer_label(exam),
        **_container_blocks(blocks, by_number),
    }


def flatten_key_blocks(exam, container, set_name):
    """Read one set's stored answer key into ``({question: [options]}, has_key)``.

    ``has_key`` says whether the set holds any key at all, which is what tells
    "this set was never filled in" apart from "this set's keys are all blank".
    """
    blocks = omr_blocks(exam)
    answers = {}
    if not isinstance(container, dict):
        return answers, False
    for block in blocks:
        raw = container.get(block["key"])
        if not isinstance(raw, dict):
            continue
        if str(raw.get("subject") or block["subject"]) != block["subject"]:
            continue
        cells = raw.get("answer")
        if not isinstance(cells, list):
            continue
        for index in range(block["count"]):
            options = parse_option_value(cells[index] if index < len(cells) else None)
            if options:
                answers[block["start"] + index] = options
    return answers, bool(answers)
