"""Working out where each block of a sheet starts, for repairing stored layouts.

A subject's ``startingNumber`` and the ``subBlockStarts`` that follow it are now
read at face value by :mod:`exams.omr_blocks`: a start that is written down is
the start the block is printed with. Before that, the sheet numbered itself
straight through and the field was a "no opinion" marker, so layouts saved at
the time are full of starts that only *look* deliberate.

The planner here is the one-off repair for those old rows. It reads a stored 1
on a later subject as the untouched default and a start that would reuse numbers
already on the sheet as a leftover, and puts the block back in sequence. It is
deliberately stricter than the runtime: it must guess what an old row meant,
whereas the runtime never second-guesses a number that was actually chosen.

Imported by the data migrations, so it must stay free of model imports.
"""


def as_int(value):
    """Best-effort int, treating anything unusable as unset."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def chunks(total, rows):
    """The per-block question counts for one subject, mirroring block_chunk_sizes."""
    per_block = as_int(rows)
    if per_block <= 0:
        return [total]
    sizes = []
    remaining = total
    while remaining > 0:
        size = min(remaining, per_block)
        sizes.append(size)
        remaining -= size
    return sizes


def _existing_sub_start(subject, index):
    """A sub-block start already written down for this subject, if any."""
    raw = subject.get("subBlockStarts")
    if isinstance(raw, (list, tuple)) and index < len(raw):
        return as_int(raw[index])
    return 0


def _overlaps(start, size, taken):
    """Whether a block at ``start`` would sit on numbers already spoken for."""
    for used_start, used_size in taken:
        if start < used_start + used_size and used_start < start + size:
            return True
    return False


def plan_numbering(subjects, rows):
    """Work out the start of every block for a legacy layout.

    Returns a list aligned with ``subjects``: the start to store, plus the
    sub-block starts that subject needs. A subject with no questions gets
    ``(None, [])`` so callers can leave it untouched.
    """
    plan = []
    taken = []
    next_question = 1
    for subject in subjects:
        total = as_int(subject.get("totalQuestions"))
        if total <= 0:
            plan.append((None, []))
            continue
        sizes = chunks(total, rows)
        declared = as_int(subject.get("startingNumber"))
        start = declared if declared > 0 else next_question
        if _overlaps(start, sizes[0], taken):
            start = next_question
        sub_starts = []
        # A sub-block starts after the main block, never on top of it.
        cursor = start + sizes[0]
        for index, size in enumerate(sizes[1:], start=1):
            declared_sub = _existing_sub_start(subject, index - 1)
            block_start = declared_sub if declared_sub > 0 else cursor
            if _overlaps(block_start, size, taken):
                block_start = cursor
            sub_starts.append(block_start)
            cursor = block_start + size
        # A subject that fits one block never enters the loop above, so the
        # cursor has to be closed out here or the next subject would be handed
        # this subject's own start instead of the number after its last one.
        cursor = start + total
        for index, size in enumerate(sizes):
            block_start = start if index == 0 else sub_starts[index - 1]
            taken.append((block_start, size))
        plan.append((start, sub_starts))
        next_question = cursor
    return plan


def rows_from(subjects, fallback=0):
    """The block height for a layout that keeps its geometry in a subject list."""
    for subject in subjects:
        if isinstance(subject, dict):
            found = as_int(subject.get("rows"))
            if found > 0:
                return found
    return as_int(fallback)


def repair_subjects(subjects, rows):
    """Apply the plan to a subject list in place, returning whether it changed.

    Kept here so the template, exam and result repairs cannot drift apart: all
    three hold the same shape and have to come out with the same numbering.
    """
    plan = plan_numbering(subjects, rows)
    changed = False
    for subject, (start, sub_starts) in zip(subjects, plan):
        if start is None:
            continue
        if subject.get("startingNumber") != start:
            subject["startingNumber"] = start
            changed = True
        if subject.get("subBlockStarts") != sub_starts:
            subject["subBlockStarts"] = sub_starts
            changed = True
    return changed
