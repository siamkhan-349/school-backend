"""Convert stored OMR answer keys to block shape and snapshot template layout.

Two things happened at once when blocks were introduced, and both are data
changes rather than schema changes:

1. Answer keys were ``{set: {subject: "1-a, 2-b c"}}`` — a compact string per
   subject, numbered from 1 *within that subject*. They are now
   ``{set: {block_N: {subject, answer}}}`` with absolute question numbers, so a
   subject split over several blocks keeps its own key per block.

2. ``rows``/``multiple``/``optionsPerRow``/``optionLabels`` were dropped when an
   exam's omr_config was saved, because the whitelist did not carry them. That
   left no record of how tall a block is, so the sheet preview guessed. They are
   read back from the template here and written into both the result config and
   the exam's own subjects, so grading and printing agree from now on.

Reversible: the old compact strings are kept on the migration as no-ops only
for the omr_config keys; answer keys are rewritten in place because the previous
shape is exactly what :func:`exams.omr_blocks.flatten_key_blocks` can no longer
read.
"""

from django.db import migrations


def _chunks(total, rows):
    if not total:
        return []
    if not rows or rows <= 0:
        return [total]
    out = []
    remaining = total
    while remaining > 0:
        size = min(remaining, rows)
        out.append(size)
        remaining -= size
    return out


def _parse_compact(value):
    """The old ``"1-a, 2-b c"`` reader, kept only for this migration."""
    out = {}
    if not isinstance(value, str):
        return out
    cleaned = value.strip().lstrip("[").rstrip("]")
    if not cleaned:
        return out
    for token in cleaned.split(","):
        trimmed = token.strip()
        if not trimmed:
            continue
        head, sep, tail = trimmed.partition("-")
        if not sep:
            continue
        q = head.strip()
        opts = tail.strip()
        if not q or not opts:
            continue
        try:
            out.setdefault(int(q), []).extend(opts.split())
        except ValueError:
            continue
    return out


def _layout(template):
    return {
        "rows": int(template.rows or 0),
        "optionsPerRow": int(template.options_per_row or 0),
        "optionLabels": list(template.option_labels or []),
        "multiple": bool(template.multiple),
    }


def forwards(apps, schema_editor):
    OmrExam = apps.get_model("exams", "OmrExam")
    OmrTemplate = apps.get_model("exams", "OmrTemplate")
    ResultHeader = apps.get_model("exams", "ResultHeader")

    for exam in OmrExam.objects.all():
        subjects = [s for s in (exam.subjects or []) if isinstance(s, dict)]
        if not subjects:
            continue

        # --- 1. find the template, then snapshot its layout onto the exam ---
        layout = {}
        result = (
            ResultHeader.objects.filter(omr_exam=exam)
            .exclude(omr_config={})
            .order_by("id")
            .first()
        )
        reference = str((result.omr_config or {}).get("template") or "") if result else ""
        if reference:
            template = OmrTemplate.objects.filter(public_id=reference).first()
            if template is None:
                template = OmrTemplate.objects.filter(name=reference).first()
            if template is not None:
                layout = _layout(template)
        if not layout:
            # No reachable template: fall back to the block sizes the subject
            # list already implies, so keys are still grouped by block.
            layout = {"rows": 0, "optionsPerRow": 0, "optionLabels": [], "multiple": False}

        changed = False
        for subject in subjects:
            if not subject.get("rows"):
                subject["rows"] = layout["rows"]
                changed = True
            if subject.get("multiple") is None:
                subject["multiple"] = layout["multiple"]
                changed = True
            if not subject.get("optionsPerRow"):
                subject["optionsPerRow"] = layout["optionsPerRow"]
                changed = True
            if not subject.get("optionLabels"):
                subject["optionLabels"] = layout["optionLabels"]
                changed = True
        if changed:
            exam.subjects = subjects
            exam.save(update_fields=["subjects"])

        # --- 2. rewrite answer keys into blocks ---
        answer_keys = exam.answer_keys or {}
        if not answer_keys:
            continue
        rows = layout["rows"]
        rebuilt = {}
        for set_name, container in answer_keys.items():
            if not isinstance(container, dict):
                continue
            rebuilt[set_name] = _convert_key_container(
                subjects, container, rows, layout["multiple"]
            )
        if rebuilt != answer_keys:
            exam.answer_keys = rebuilt
            exam.save(update_fields=["answer_keys"])

    # --- 3. make the layout survive in each result's omr_config ---
    for header in ResultHeader.objects.all():
        config = header.omr_config or {}
        if not isinstance(config, dict) or not config:
            continue
        reference = str(config.get("template") or "").strip()
        if not reference:
            continue
        template = OmrTemplate.objects.filter(public_id=reference).first()
        if template is None:
            template = OmrTemplate.objects.filter(name=reference).first()
        if template is None:
            continue
        layout = _layout(template)
        if all(config.get(k) == v for k, v in layout.items()):
            continue
        config.update(layout)
        # Per-subject snapshots, so grading reads the same numbers the sheet printed.
        subjects = config.get("subjects")
        if isinstance(subjects, list):
            for subject in subjects:
                if not isinstance(subject, dict):
                    continue
                subject.setdefault("rows", layout["rows"])
                subject.setdefault("multiple", layout["multiple"])
                subject.setdefault("optionsPerRow", layout["optionsPerRow"])
                subject.setdefault("optionLabels", layout["optionLabels"])
            config["subjects"] = subjects
        header.omr_config = config
        header.save(update_fields=["omr_config"])


def _convert_key_container(subjects, container, rows, multiple):
    """Turn one set's compact ``{subject: "1-a, 2-b c"}`` into block shape.

    A block is written for every printed block, keyed by its position in the
    sheet, even when the subject has no key for it. Skipping the empty ones
    would shift every later block number down by one, and the grader reads a
    key by block number, so it would then look at the wrong block.
    """
    result = {"multiple_answer": "yes" if multiple else "no"}
    block_no = 0
    next_q = 1
    for subject in subjects:
        subject_name = str(subject.get("subject") or "")
        total = int(subject.get("totalQuestions") or 0)
        if total <= 0:
            continue
        # This runs before 0012 repairs the stored starting numbers, when every
        # subject still carries the old "unset" default of 1. A declared start
        # therefore only counts here when it moves the subject past where the
        # sheet already is, which is the same result 0012 later writes down as
        # explicit numbers.
        try:
            declared = int(subject.get("startingNumber"))
        except (TypeError, ValueError):
            declared = 0
        start = declared if declared > next_q else next_q

        local = _parse_compact(container.get(subject_name))
        sizes = _chunks(total, rows)
        stride = sizes[0] if len(sizes) > 1 else 0
        for block_index, size in enumerate(sizes):
            block_no += 1
            # The old compact strings number from 1 *within* the subject, so the
            # second block of a split subject continues from rows+1 instead of
            # starting over at 1.
            local_start = block_index * stride
            cells = []
            for offset in range(size):
                opts = sorted(local.get(local_start + offset + 1) or [])
                cells.append("-".join(opts))
            result[f"block_{block_no}"] = {"subject": subject_name, "answer": cells}
        next_q = start + total
    return result


def _block_items(container):
    """Yield a set's blocks in printed order, whatever order the JSON is in."""
    blocks = []
    for key, raw in container.items():
        if not key.startswith("block_") or not isinstance(raw, dict):
            continue
        try:
            index = int(key.split("_", 1)[1])
        except (IndexError, ValueError):
            continue
        blocks.append((index, str(raw.get("subject") or ""), raw.get("answer") or []))
    blocks.sort(key=lambda item: item[0])
    return blocks


def _restore_key_container(container):
    """Turn block shape back into the old compact ``{subject: "1-a, 2-b c"}``."""
    merged = {}
    # The blocks of one subject appear in printed order, so the running count of
    # cells already seen for that subject is where the next block started. That
    # is what turns absolute question numbers back into the old numbering that
    # restarted at 1 for every subject.
    consumed = {}
    for _index, subject_name, cells in _block_items(container):
        if not subject_name:
            continue
        base = consumed.get(subject_name, 0)
        target = merged.setdefault(subject_name, {})
        for offset, cell in enumerate(cells):
            opts = [o for o in str(cell or "").split("-") if o]
            if opts:
                target[base + offset + 1] = opts
        consumed[subject_name] = base + len(cells)
    return {
        subject_name: ", ".join(f"{q}-{' '.join(answers[q])}" for q in sorted(answers))
        for subject_name, answers in merged.items()
        if answers
    }


def _layout(template):
    return {
        "rows": int(template.rows or 0),
        "optionsPerRow": int(template.options_per_row or 0),
        "optionLabels": list(template.option_labels or []),
        "multiple": bool(template.multiple),
    }


def backwards(apps, schema_editor):
    """Restore the compact per-subject key strings from the block shape."""
    OmrExam = apps.get_model("exams", "OmrExam")
    for exam in OmrExam.objects.all():
        answer_keys = exam.answer_keys or {}
        if not answer_keys:
            continue
        restored = {}
        for set_name, container in answer_keys.items():
            if not isinstance(container, dict):
                restored[set_name] = container
                continue
            restored[set_name] = _restore_key_container(container)
        if restored != answer_keys:
            exam.answer_keys = restored
            exam.save(update_fields=["answer_keys"])


class Migration(migrations.Migration):

    dependencies = [
        ('exams', '0010_omrmark_answer_name'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
