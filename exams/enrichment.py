"""Pure enrichment/evaluation helpers mirroring the frontend mock logic."""

from decimal import Decimal

from exams.omr_blocks import (
    blocks_of_subjects,
    flatten_answer_blocks,
    flatten_key_blocks,
    omr_blocks,
    omr_subjects_of,
    parse_option_value,
    rebuild_edited_blocks,
)

GRADE_BANDS = [
    (80, "A+", 5),
    (70, "A", 4),
    (60, "B", 3.5),
    (50, "C", 3),
    (40, "D", 2),
    (0, "F", 0),
]


def to_number(value, default=0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def grade_for(marks, full_marks):
    percentage = (marks / full_marks) * 100 if full_marks > 0 else 0
    for minimum, grade, _point in GRADE_BANDS:
        if percentage >= minimum:
            return grade
    return "F"


def is_passing_split(
    marks_obtained,
    full_marks,
    pass_marks,
    pass_rule="separate",
    mcq_marks=0,
    mcq_full_marks=0,
    mcq_pass_marks=0,
    written_marks=0,
    written_full_marks=0,
    written_pass_marks=0,
):
    mcq_full = mcq_full_marks or 0
    written_full = written_full_marks or 0
    total_full = (mcq_full + written_full) or full_marks
    total_pass = ((mcq_pass_marks or 0) + (written_pass_marks or 0)) or pass_marks
    ratio_ok = total_full == 0 or marks_obtained / total_full >= 0.4
    if pass_rule == "combined":
        return marks_obtained >= total_pass and ratio_ok
    mcq_ok = (not mcq_full) or (mcq_pass_marks or 0) <= 0 or (mcq_marks or 0) >= (mcq_pass_marks or 0)
    written_ok = (
        (not written_full)
        or (written_pass_marks or 0) <= 0
        or (written_marks or 0) >= (written_pass_marks or 0)
    )
    return mcq_ok and written_ok and marks_obtained >= total_pass and ratio_ok


def grade_for_result(marks_obtained, full_marks, pass_marks, section):
    mcq_full = to_number(section.get("mcqFullMarks"))
    written_full = to_number(section.get("writtenFullMarks"))
    total_full = (mcq_full + written_full) or full_marks
    total_pass = (to_number(section.get("mcqPassMarks")) + to_number(section.get("writtenPassMarks"))) or pass_marks
    if not total_full:
        return {
            "grade": "",
            "isPassing": False,
            "percentage": 0,
            "mcqPass": False,
            "writtenPass": False,
        }
    percentage = round((marks_obtained / total_full) * 100)
    rule = "combined" if section.get("passRule") == "combined" else "separate"
    is_passing = is_passing_split(
        marks_obtained,
        full_marks=total_full,
        pass_marks=total_pass,
        pass_rule=rule,
        mcq_marks=to_number(section.get("mcqMarks")),
        mcq_full_marks=to_number(section.get("mcqFullMarks")),
        mcq_pass_marks=to_number(section.get("mcqPassMarks")),
        written_marks=to_number(section.get("writtenMarks")),
        written_full_marks=to_number(section.get("writtenFullMarks")),
        written_pass_marks=to_number(section.get("writtenPassMarks")),
    )
    grade = grade_for(marks_obtained, total_full) if is_passing else "F"
    # Per-section verdicts, so the UI and any report can say *which* section
    # failed instead of only that the student failed. A section with no pass mark
    # configured is always treated as cleared.
    rule_combined = rule == "combined"
    mcq_pass = True if rule_combined else (
        not to_number(section.get("mcqFullMarks"))
        or to_number(section.get("mcqPassMarks")) <= 0
        or to_number(section.get("mcqMarks")) >= to_number(section.get("mcqPassMarks"))
    )
    written_pass = True if rule_combined else (
        not to_number(section.get("writtenFullMarks"))
        or to_number(section.get("writtenPassMarks")) <= 0
        or to_number(section.get("writtenMarks")) >= to_number(section.get("writtenPassMarks"))
    )
    return {
        "grade": grade,
        "isPassing": is_passing,
        "percentage": percentage,
        "mcqPass": mcq_pass,
        "writtenPass": written_pass,
    }


def taken_subjects_by_student(student_ids):
    """What each student takes, by string id, in one query.

    A student's record (StudentSubject) is the only thing that says which
    subjects are theirs. An exam can cover six subjects while a student takes
    four of them — grading all six would fail them on papers they never sat.
    Students with nothing on record keep the old behaviour (every subject
    counts), so older data without subject rows does not go blank.
    """
    from students.models import StudentSubject, student_pks

    pks = student_pks(student_ids or [])
    taken = {}
    if not pks:
        return taken
    for student_id, label in (
        StudentSubject.objects.filter(student_id__in=pks)
        .values_list("student_id", "subject__label")
        .order_by("student_id", "subject__label")
    ):
        taken.setdefault(str(student_id), set()).add(label)
    return taken


def result_subject_configs(result):
    cfg = result.get("paperConfig") or {}
    subjects = cfg.get("subjects") if isinstance(cfg, dict) else None
    if not isinstance(subjects, list) or len(subjects) <= 1:
        return []
    configs = []
    for s in subjects:
        total_questions = to_number(s.get("totalQuestions"))
        per_mcq_marks = to_number(s.get("perMcqMarks"))
        mcq_full = total_questions * per_mcq_marks
        written_full = to_number(s.get("writtenFullMarks"))
        written_pass = to_number(s.get("writtenPassMarks"))
        configs.append(
            {
                "subject": str(s.get("subject") or ""),
                "fullMarks": mcq_full + written_full,
                "passMarks": to_number(s.get("passMarks")) + written_pass,
                "mcqFullMarks": mcq_full,
                "mcqPassMarks": to_number(s.get("passMarks")),
                "writtenFullMarks": written_full,
                "writtenPassMarks": written_pass,
                "passRule": "combined" if s.get("passMode") == "combined" else "separate",
            }
        )
    return configs


def clamp_to(value, maximum):
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = 0
    if value != value:  # NaN
        return 0
    return max(0, min(value, maximum))


def enrich_result_record(result):
    full_marks = to_number(result.get("fullMarks"))
    pass_marks = to_number(result.get("passMarks"))
    mcq_full = to_number(result.get("mcqFullMarks"))
    written_full = to_number(result.get("writtenFullMarks"))
    entries = [dict(e) for e in (result.get("entries") or [])]
    subject_configs = result_subject_configs(result)
    multi_subject = len(subject_configs) > 1

    with_totals = []
    for entry in entries:
        if entry.get("mcqMarks") is not None or entry.get("writtenMarks") is not None:
            marks = to_number(entry.get("mcqMarks")) + to_number(entry.get("writtenMarks"))
        else:
            marks = to_number(entry.get("marksObtained"))
        entry["marksObtained"] = marks
        with_totals.append(entry)

    sorted_marks = sorted((to_number(e.get("marksObtained")) for e in with_totals), reverse=True)

    taken_map = taken_subjects_by_student([e.get("studentId") for e in with_totals])

    graded = []
    for entry in with_totals:
        marks_obtained = to_number(entry.get("marksObtained"))
        if multi_subject:
            taken = taken_map.get(str(entry.get("studentId") or ""))
            cfgs = (
                [c for c in subject_configs if c["subject"] in taken]
                if taken
                else subject_configs
            )
            saved = entry.get("subjectMarks") or {}
            rebuilt = {}
            total = 0.0
            any_data = False
            all_pass = True
            for cfg in cfgs:
                s = saved.get(cfg["subject"]) or {}
                has = s.get("mcqMarks") is not None or s.get("writtenMarks") is not None
                if has:
                    any_data = True
                sub_mcq = clamp_to(to_number(s.get("mcqMarks")), cfg["mcqFullMarks"])
                sub_written = clamp_to(to_number(s.get("writtenMarks")), cfg["writtenFullMarks"])
                subject_obtained = round((sub_mcq + sub_written) * 100) / 100
                gm = grade_for_result(
                    subject_obtained,
                    cfg["fullMarks"] or 1,
                    cfg["passMarks"],
                    {
                        "mcqMarks": sub_mcq,
                        "mcqFullMarks": cfg["mcqFullMarks"],
                        "mcqPassMarks": cfg["mcqPassMarks"],
                        "writtenMarks": sub_written,
                        "writtenFullMarks": cfg["writtenFullMarks"],
                        "writtenPassMarks": cfg["writtenPassMarks"],
                        "passRule": cfg["passRule"],
                    },
                )
                rebuilt[cfg["subject"]] = {
                    "mcqMarks": sub_mcq,
                    "writtenMarks": sub_written,
                    "marksObtained": subject_obtained,
                    "fullMarks": cfg["fullMarks"],
                    "passMarks": cfg["passMarks"],
                    "mcqFullMarks": cfg["mcqFullMarks"],
                    "mcqPassMarks": cfg["mcqPassMarks"],
                    "writtenFullMarks": cfg["writtenFullMarks"],
                    "writtenPassMarks": cfg["writtenPassMarks"],
                    "remarks": str(s.get("remarks") or ""),
                    "grade": gm["grade"],
                    "isPassing": gm["isPassing"],
                    "mcqPass": gm["mcqPass"],
                    "writtenPass": gm["writtenPass"],
                }
                total += subject_obtained
                if not has or not gm["isPassing"]:
                    all_pass = False
            total_rounded = round(total * 100) / 100
            # The entry total sums every subject, so the denominator has to be the
            # sum of the subject full marks too. The result-level fullMarks is the
            # per-subject value, and using it made a 6-subject exam report 600%.
            overall_full = sum(to_number(cfg.get("fullMarks")) for cfg in cfgs) or full_marks
            overall_pct = (
                round((total_rounded / overall_full) * 100) if overall_full > 0 else 0
            )
            overall_passing = any_data and all_pass
            # The multi-subject overall grade must respect the verdict. Grading on
            # percentage alone handed an A+ to a student who failed a section, so
            # the card could show a top grade next to "Fail". This mirrors the
            # single-subject path, where grade_for_result() falls back to "F".
            overall_grade = grade_for(total_rounded, overall_full or 1) if overall_passing else "F"
            try:
                rank = sorted_marks.index(total_rounded) + 1
            except ValueError:
                rank = 1
            percentile = (
                round(((len(entries) - rank + 1) / len(entries)) * 100)
                if entries
                else 0
            )
            graded.append(
                {
                    **entry,
                    "marksObtained": total_rounded,
                    "subjectMarks": rebuilt,
                    "grade": overall_grade,
                    "isPassing": overall_passing,
                    "mcqPass": all(bool(s.get("mcqPass")) for s in rebuilt.values()),
                    "writtenPass": all(bool(s.get("writtenPass")) for s in rebuilt.values()),
                    "percentage": overall_pct,
                    "percentile": percentile,
                    "rank": rank,
                }
            )
        else:
            gm = grade_for_result(
                marks_obtained,
                full_marks,
                pass_marks,
                {
                    "mcqMarks": to_number(entry.get("mcqMarks")),
                    "mcqFullMarks": mcq_full,
                    "mcqPassMarks": to_number(result.get("mcqPassMarks")),
                    "writtenMarks": to_number(entry.get("writtenMarks")),
                    "writtenFullMarks": written_full,
                    "writtenPassMarks": to_number(result.get("writtenPassMarks")),
                    "passRule": str(result.get("passRule") or "separate"),
                },
            )
            try:
                rank = sorted_marks.index(marks_obtained) + 1
            except ValueError:
                rank = 1
            percentile = (
                round(((len(entries) - rank + 1) / len(entries)) * 100)
                if entries
                else 0
            )
            graded.append(
                {
                    **entry,
                    "marksObtained": marks_obtained,
                    "grade": gm["grade"],
                    "isPassing": gm["isPassing"],
                    "mcqPass": gm["mcqPass"],
                    "writtenPass": gm["writtenPass"],
                    "percentage": gm["percentage"],
                    "percentile": percentile,
                    "rank": rank,
                }
            )

    graded.sort(key=lambda e: to_number(e.get("marksObtained")), reverse=True)
    passing = sum(1 for e in graded if e.get("isPassing"))
    pass_rate = round((passing / len(graded)) * 100) if graded else 0

    return {
        **result,
        "fullMarks": full_marks,
        "passMarks": pass_marks,
        "mcqFullMarks": mcq_full,
        "writtenFullMarks": written_full,
        "passRate": pass_rate,
        "entries": graded,
    }


def result_totals(payload):
    mcq_full = to_number(payload.get("mcqFullMarks"))
    written_full = to_number(payload.get("writtenFullMarks"))
    mcq_pass = to_number(payload.get("mcqPassMarks"))
    written_pass = to_number(payload.get("writtenPassMarks"))
    if not mcq_full and not written_full:
        cfg = payload.get("paperConfig") or {}
        subjects = cfg.get("subjects") if isinstance(cfg, dict) else None
        if isinstance(subjects, list) and len(subjects) == 1:
            first = subjects[0]
            mcq_full = to_number(first.get("totalQuestions")) * to_number(first.get("perMcqMarks"))
            written_full = to_number(first.get("writtenFullMarks"))
            mcq_pass = to_number(first.get("passMarks"))
            written_pass = to_number(first.get("writtenPassMarks"))
    full_marks = (mcq_full + written_full) or to_number(payload.get("fullMarks"))
    pass_marks = (mcq_pass + written_pass) or to_number(payload.get("passMarks"))
    return {
        "mcqFull": mcq_full,
        "writtenFull": written_full,
        "mcqPass": mcq_pass,
        "writtenPass": written_pass,
        "fullMarks": full_marks,
        "passMarks": pass_marks,
    }


def clean_sub_block_starts(raw):
    """Read a subject's sub-block starts as a list of ints, keeping every slot.

    A blank slot has to survive as 0 because it belongs to one specific block:
    dropping it would shift every later sub-block up a slot and renumber the
    sheet. 0 means "carry on from the block above".
    """
    if not isinstance(raw, (list, tuple)):
        return []
    return [max(0, int(to_number(value) or 0)) for value in raw]


def paper_config_from(payload):
    cfg = payload.get("paperConfig") or {}
    if not isinstance(cfg, dict) or not cfg:
        return {}
    out = {
        "totalQuestions": to_number(cfg.get("totalQuestions")),
        "perMcqMarks": to_number(cfg.get("perMcqMarks")),
        "perMcqNegativeMarks": to_number(cfg.get("perMcqNegativeMarks")),
        "totalSets": to_number(cfg.get("totalSets")) or 1,
        # How many questions fit in one printed block. Subjects with more get
        # split across blocks, so this decides the whole sheet layout and has
        # to survive into the exam — dropping it here is what used to leave the
        # sheet preview guessing.
        "rows": int(to_number(cfg.get("rows"))) or 0,
        "optionsPerRow": int(to_number(cfg.get("optionsPerRow"))) or 0,
    }
    if isinstance(cfg.get("optionLabels"), list):
        out["optionLabels"] = [str(label) for label in cfg["optionLabels"]]
    if cfg.get("multiple") is not None:
        out["multiple"] = bool(cfg.get("multiple"))
    subjects = cfg.get("subjects") if isinstance(cfg.get("subjects"), list) else None
    if subjects:
        mapped = []
        for s in subjects:
            item = {
                "subject": str(s.get("subject") or ""),
                "totalQuestions": to_number(s.get("totalQuestions")),
                # The super-admin's declared start for this subject, which is
                # what the sheet prints and what grading counts from.
                "startingNumber": int(to_number(s.get("startingNumber"))) or 0,
                # Where each extra block of a split subject begins. Length is
                # kept so a blank slot stays attached to the block it belongs to.
                "subBlockStarts": clean_sub_block_starts(s.get("subBlockStarts")),
                "perMcqMarks": to_number(s.get("perMcqMarks")),
                "passMarks": to_number(s.get("passMarks")),
                "negativeMark": to_number(s.get("negativeMark")),
                "passMode": "combined" if s.get("passMode") == "combined" else "separate",
            }
            for key in ("writtenFullMarks", "writtenPassMarks"):
                if s.get(key) is not None:
                    item[key] = to_number(s.get(key))
            # Layout the exam has to own, because a later template edit must not
            # change how this paper prints or is graded.
            if s.get("multiple") is not None:
                item["multiple"] = bool(s.get("multiple"))
            if s.get("optionsPerRow") is not None:
                item["optionsPerRow"] = int(to_number(s.get("optionsPerRow")))
            if isinstance(s.get("optionLabels"), list):
                item["optionLabels"] = [str(label) for label in s["optionLabels"]]
            if s.get("rows") is not None:
                item["rows"] = int(to_number(s.get("rows")))
            mapped.append(item)
        out["subjects"] = mapped
    return out


def split_csv_line(line):
    """Split one CSV row, honouring quoted fields.

    A quoted field keeps its commas, and a doubled quote inside it is a literal
    quote. That second rule is what makes the ``answers`` column work: it holds
    a JSON object, so every quote in it is written doubled and has to come back
    out as a single quote. Stripping quotes the way this used to left the cell
    as ``{answer_block:{block_1:{...}}}``, which is not valid JSON, and every
    such row was rejected as malformed.
    """
    parts = []
    current = []
    in_quotes = False
    index = 0
    length = len(line)
    while index < length:
        ch = line[index]
        if ch == '"':
            if in_quotes and index + 1 < length and line[index + 1] == '"':
                current.append('"')
                index += 2
                continue
            in_quotes = not in_quotes
            index += 1
            continue
        if ch == "," and not in_quotes:
            parts.append("".join(current))
            current = []
            index += 1
            continue
        current.append(ch)
        index += 1
    parts.append("".join(current))
    return parts


def omr_subject_segments(exam):
    """One entry per printed block, with the absolute question numbers it owns."""
    return omr_blocks(exam)


def build_key_map_for_set(exam, set_name):
    answer_keys = exam.get("answerKeys") or {}
    if not isinstance(answer_keys, dict):
        return {}
    answers, _has_key = flatten_key_blocks(exam, answer_keys.get(set_name), set_name)
    return answers


def classify_answer(selected, key, multiple):
    """Grade one question and say *why*.

    A question is correct when at least one ticked option is in the key and
    every ticked option is also in the key. So a multi-answer question counts as
    correct when the student ticks only one of its correct options, but ticking
    anything outside the key is always wrong. On a single-answer sheet two
    bubbles on one question is a double fill and is wrong even when both are
    correct options.
    """
    picked = sorted(selected or [])
    expected = sorted(key or [])
    if not expected:
        return "skipped", "no_key"
    if not picked:
        return "skipped", "not_answered"
    if not any(opt in expected for opt in picked):
        return "wrong", "wrong_option"
    if not multiple and len(picked) > 1:
        return "wrong", "double_bubble"
    if any(opt not in expected for opt in picked):
        return "wrong", "extra_bubble"
    reason = "exact" if len(picked) == len(expected) else "partial"
    return "correct", reason


def compute_counts_in_range(answers, key_map, block, multiple=False, selected_cells=None, key_cells=None):
    """Grade one block's questions and keep a per-question explanation.

    ``answers`` and ``key_map`` are the flat, question-numbered maps used by the
    scanner path. When a block's own cell arrays are given (``selected_cells`` and
    ``key_cells``) those are used instead, because on a paper where subjects reuse
    question numbers the flat maps are ambiguous across blocks.
    """
    correct = wrong = skipped = 0
    details = {}
    for q in range(block["start"], block["end"] + 1):
        offset = q - block["start"]
        if selected_cells is not None:
            raw_selected = (selected_cells[offset] if offset < len(selected_cells) else "") or ""
            selected = sorted(parse_option_value(raw_selected))
        else:
            selected = sorted(answers.get(q) or [])
        if key_cells is not None:
            raw_key = (key_cells[offset] if offset < len(key_cells) else "") or ""
            expected = sorted(parse_option_value(raw_key))
        else:
            expected = sorted(key_map.get(q) or [])
        status, reason = classify_answer(selected, expected, multiple)
        if status == "correct":
            correct += 1
        elif status == "wrong":
            wrong += 1
        else:
            skipped += 1
        details[str(q)] = {
            "selected": selected,
            "key": expected,
            "status": status,
            "reason": reason,
        }
    return {
        "correct": correct,
        "wrong": wrong,
        "skipped": skipped,
        "details": details,
    }


def _subject_marks_entry():
    return {"correctCount": 0, "wrongCount": 0, "skippedCount": 0, "totalMarks": 0.0}


def evaluate_omr_mark(exam, payload):
    """Score a student's filled sheet against the answer key for their set."""
    set_name = str(payload.get("questionSet") or "1")
    raw_answers = payload.get("answers")
    if isinstance(raw_answers, str):
        raw_answers = {}
    answers, meta = flatten_answer_blocks(exam, raw_answers)
    blocks = omr_blocks(exam)
    # A subject that is not part of this mark is left out of the blocks that get
    # graded, never out of the exam's own subject list. A block's key is its
    # position in that list, and its starting number is read from the subject
    # before it, so removing a subject from the list would move every block after
    # it along by one and the sheet's stored answer arrays would then be read
    # against the wrong block's key. A sheet with a block dropped out of the
    # middle of it would quietly lose the marks for everything after it.
    excluded = {
        str(name or "").strip().lower()
        for name in (payload.get("excludedSubjects") or [])
        if str(name or "").strip()
    }
    graded = [
        block
        for block in blocks
        if str(block.get("subject") or "").strip().lower() not in excluded
    ]
    key_map = build_key_map_for_set(exam, set_name)
    # Each block is graded from its own stored arrays rather than from the flat
    # question-numbered maps. Subjects that reuse question numbers would otherwise
    # be compared against whichever block was read last.
    answer_keys = exam.get("answerKeys") or {}
    key_container = answer_keys.get(set_name) if isinstance(answer_keys, dict) else None
    sheet_blocks = raw_answers.get("answer_block") if isinstance(raw_answers, dict) else None
    # A sheet sent in the old flat form has no blocks to read, so the flat maps
    # stay in use for it. A block-form sheet is read per block, where a missing
    # block means "not filled in" rather than "reuse another subject's numbers".
    use_sheet_blocks = isinstance(sheet_blocks, dict)
    if not use_sheet_blocks:
        sheet_blocks = {}
    roll = payload.get("roll", meta.get("roll"))
    sheet_set = str(payload.get("set") or meta.get("set") or "")
    multi = len(graded) > 1
    subject_marks = {}
    subject_order = []
    subject_order.extend(group["subject"] for group in omr_subjects_of(graded))
    for subject in subject_order:
        subject_marks.setdefault(subject, _subject_marks_entry())
    correct = wrong = skipped = 0
    marks = 0.0
    full_marks = 0.0
    question_details = {}
    # A question number belongs to more than one subject when the blocks' ranges
    # overlap, which is what makes a flat per-question view ambiguous.
    overlapping_numbers = len({block["start"] for block in graded}) < len(graded)
    for block in graded:
        stored_sheet = sheet_blocks.get(block["key"])
        stored_key = key_container.get(block["key"]) if isinstance(key_container, dict) else None
        # A stored block only counts when it still names the same subject, so a
        # sheet from a different layout is graded as blank rather than misread.
        sheet_cells = None
        if use_sheet_blocks:
            if isinstance(stored_sheet, dict) and str(
                stored_sheet.get("subject") or block["subject"]
            ) == block["subject"]:
                sheet_cells = list(stored_sheet.get("answer") or [])[: block["count"]]
            else:
                sheet_cells = []
        key_cells = None
        if isinstance(key_container, dict):
            if isinstance(stored_key, dict) and str(
                stored_key.get("subject") or block["subject"]
            ) == block["subject"]:
                key_cells = list(stored_key.get("answer") or [])[: block["count"]]
            else:
                # A key stored per block that is missing here means this subject
                # has no key for the set, so its questions stay ungraded.
                key_cells = []
        counts = compute_counts_in_range(
            answers,
            key_map,
            block,
            bool(block.get("multiple")),
            selected_cells=sheet_cells,
            key_cells=key_cells,
        )
        # Question numbers repeat across subjects on some papers, so the details
        # are filed under the block's key when the numbers collide. Without a
        # collision the plain question number is kept, which is the shape the UI
        # reads and what every already-saved mark holds.
        if overlapping_numbers:
            for number, detail in counts["details"].items():
                question_details[f"{block['key']}:{number}"] = detail
        else:
            question_details.update(counts["details"])
        full = block["count"] * block["perMcqMarks"]
        block_marks = max(
            0.0,
            round(
                (counts["correct"] * block["perMcqMarks"] - counts["wrong"] * block["negativeMark"])
                * 100
            )
            / 100,
        )
        correct += counts["correct"]
        wrong += counts["wrong"]
        skipped += counts["skipped"]
        marks += block_marks
        full_marks += full
        if multi:
            # A subject split over several blocks is still one subject, so its
            # counts and marks add up across every block it owns.
            entry = subject_marks.setdefault(block["subject"], _subject_marks_entry())
            entry["correctCount"] += counts["correct"]
            entry["wrongCount"] += counts["wrong"]
            entry["skippedCount"] += counts["skipped"]
            entry["totalMarks"] += full
            entry["marksObtained"] = max(
                0.0,
                round(
                    (
                        entry["correctCount"] * block["perMcqMarks"]
                        - entry["wrongCount"] * block["negativeMark"]
                    )
                    * 100
                )
                / 100,
            )
    # The denominator has to be the summed segment full marks (questions x per-question
    # marks). Reading the bare question count here reported 24/10 for a 10-question,
    # 5-marks-per-question paper, so percentages above 100 and a bogus grade.
    total_marks = full_marks or to_number(exam.get("totalQuestions"))
    if multi:
        for entry in subject_marks.values():
            entry["grade"] = grade_for(entry["marksObtained"], entry["totalMarks"] or 1)
    result = {
        # Saved with the mark so a later answer-key edit cannot rewrite history.
        "questionDetails": question_details,
        "evaluatedByOmr": True,
        "correctCount": correct,
        "wrongCount": wrong,
        "skippedCount": skipped,
        "marksObtained": round(marks * 100) / 100,
        "totalMarks": total_marks,
        "grade": grade_for(round(marks * 100) / 100, total_marks or 1),
    }
    if multi:
        result["subjectMarks"] = subject_marks
    # Only the blocks the client actually edited are rebuilt; the rest are carried
    # across as they were stored. On a paper where subjects reuse question numbers
    # a full round trip through question numbers would overwrite every subject
    # with the last block's answers.
    edited = payload.get("editedBlocks")
    if isinstance(edited, str):
        edited = [edited]
    if not edited:
        edited = blocks_of_subjects(graded, payload.get("editedSubjects"))
    result["answers"] = rebuild_edited_blocks(
        exam,
        raw_answers,
        edited,
        {
            "answer_name": str(payload.get("answerName") or meta.get("answer_name") or ""),
            "exam_id": str(payload.get("examId") or exam.get("id") or ""),
            "roll": roll,
            "set": str(payload.get("set") or meta.get("set") or ""),
        },
    )
    return result


def decimal_to_number(value):
    try:
        return float(Decimal(str(value)))
    except (TypeError, ValueError):
        return 0