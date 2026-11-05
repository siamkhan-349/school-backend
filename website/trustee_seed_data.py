"""Draft Board-of-Trustees profile text.

Written by hand to fill the blanks left by the Managing Committee data (that
table has names and positions only — no biographies or messages). The bios are
deliberately general and non-factual about individuals: they describe the role
on the board rather than inventing personal history. Replace them with the
trustees' real words from the panel (Website → Board of Trustees).

Keyed by the person's name as it appears in the committee table.
"""

# name -> {"career": ..., "message": ...}
TRUSTEE_DRAFTS = {
    "Delwar Hosain": {
        "career": (
            "Chairperson of the Board of Trustees.\n"
            "Guides the board's decisions on policy, finance and long-term planning, and "
            "works with the Principal and the Managing Committee to keep the school's mission "
            "at the centre of every decision."
        ),
        "message": (
            "Our school grows when the whole community — teachers, parents and the board — "
            "works in the same direction. My door stays open to every one of our families."
        ),
    },
    "Md Shofiqul Alam": {
        "career": (
            "Vice-Chairperson of the Board of Trustees.\n"
            "Supports the Chairperson and leads board reviews of academic progress and "
            "school development projects."
        ),
        "message": "",
    },
    "Dr. Soaib Ahmed Gibran": {
        "career": (
            "Vice-Chairperson of the Board of Trustees.\n"
            "Advises the board on academic standards, teacher development and the use of "
            "technology in the classroom."
        ),
        "message": (
            "A good school is built by good teachers who are given the time, tools and trust "
            "to do their work well."
        ),
    },
    "Noor Jahan Shams": {
        "career": (
            "Member Secretary of the Board of Trustees.\n"
            "Keeps the board's records and minutes, coordinates meeting agendas and ensures "
            "that decisions are communicated to the school administration."
        ),
        "message": "",
    },
    "Sabrina Islam": {
        "career": (
            "Member Secretary of the Board of Trustees.\n"
            "Supports the board's record-keeping, correspondence and follow-up on approved "
            "initiatives."
        ),
        "message": "",
    },
    "Maliha Chaudhury": {
        "career": (
            "Member Secretary of the Board of Trustees.\n"
            "Helps coordinate board meetings and the documentation of the board's programmes."
        ),
        "message": "",
    },
    "Capt. Farhat H. Jamil": {
        "career": (
            "Member Secretary of the Board of Trustees.\n"
            "Contributes to the board's work on campus safety, discipline and school "
            "infrastructure."
        ),
        "message": "",
    },
    "Md. Shahidul Kabir Khan": {
        "career": (
            "Member Secretary of the Board of Trustees.\n"
            "Supports the board on financial oversight and the planning of new facilities."
        ),
        "message": "",
    },
    "Md. Harun Or-rashid": {
        "career": (
            "Teacher's Representative on the Board of Trustees.\n"
            "Brings the teaching staff's day-to-day perspective to board discussions, from "
            "curriculum matters to classroom facilities."
        ),
        "message": (
            "The classroom is where all our plans are tested — teachers' voices deserve a "
            "place at the table."
        ),
    },
    "Sabiha Mahbub Prascovia": {
        "career": (
            "Teacher's Representative on the Board of Trustees.\n"
            "Represents the teaching staff in board decisions on academic policy, teacher "
            "welfare and classroom resources."
        ),
        "message": "",
    },
    "Md. Wahid Khan": {
        "career": (
            "Parent's Representative on the Board of Trustees.\n"
            "Carries the views of our families to the board and follows up on matters that "
            "affect students' daily experience."
        ),
        "message": (
            "As a parent, I believe trust between home and school is the foundation of a "
            "child's success."
        ),
    },
    "Hasifa Rahman": {
        "career": (
            "Parent's Representative on the Board of Trustees.\n"
            "Represents parents' interests in board discussions on student welfare, "
            "communication and community events."
        ),
        "message": "",
    },
}

# Rows with the same position are one role on the board. Only "Treasurer" is
# deliberately absent: the committee table gives that seat to the same person
# who already holds "Member Secretary", so the draft skips the duplicate.
ROLE_LABELS = {
    "chairperson": "Chairperson",
    "vice-chairperson": "Vice-Chairperson",
    "member-secretary": "Member Secretary",
    "members-secretary": "Members Secretary",
    "teacher-s-representative": "Teacher's Representative",
    "teacher-s-representatives": "Teacher's Representative",
    "parent-s-representative": "Parent's Representative",
    "parent-s-representatives": "Parent's Representative",
    "committee-member": "Member",
}


def role_label(position):
    """Readable role for a seat label like 'Members Secretary' / 'Treasurer'."""
    from django.utils.text import slugify

    cleaned = (position or "").replace("’", "'").strip()
    return ROLE_LABELS.get(slugify(cleaned), cleaned or "Member")
