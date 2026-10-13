from importlib import import_module

import json

from django.test import SimpleTestCase

from exams.enrichment import evaluate_omr_mark, split_csv_line
from exams.omr_blocks import (
    block_chunk_sizes,
    blocks_of_subjects,
    build_answer_blocks,
    build_key_blocks,
    flatten_answer_blocks,
    flatten_key_blocks,
    omr_blocks,
    omr_subjects_of,
    parse_option_value,
    rebuild_edited_blocks,
)

# The live omt_007 paper: 15 rows, four subjects, 30 of them General Knowledge
# so it is the one that has to split across two blocks.
EXAM = {
    "totalQuestions": 75,
    "perMcqMarks": 1,
    "perMcqNegativeMarks": 0.25,
    "rows": 15,
    "multiple": True,
    "optionsPerRow": 4,
    "optionLabels": ["A", "B", "C", "D"],
    "subjects": [
        {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 1, "negativeMark": 0.25},
        {"subject": "English", "totalQuestions": 15, "startingNumber": 16, "negativeMark": 0.25},
        {
            "subject": "General Knowledge",
            "totalQuestions": 30,
            "startingNumber": 31,
            "negativeMark": 0.25,
        },
        {
            "subject": "Elective English",
            "totalQuestions": 15,
            "startingNumber": 61,
            "negativeMark": 0.25,
        },
    ],
}


class ParseOptionValueTests(SimpleTestCase):
    def test_blank_and_single(self):
        self.assertEqual(parse_option_value(""), [])
        self.assertEqual(parse_option_value(None), [])
        self.assertEqual(parse_option_value("  "), [])
        self.assertEqual(parse_option_value("3"), ["3"])

    def test_multi_bubble_shapes(self):
        self.assertEqual(parse_option_value("2-4"), ["2", "4"])
        self.assertEqual(parse_option_value("2,4"), ["2", "4"])
        self.assertEqual(parse_option_value(["2", "4"]), ["2", "4"])
        self.assertEqual(parse_option_value(2), ["2"])
        # Duplicates collapse and the result is ordered.
        self.assertEqual(parse_option_value("4-2-4"), ["2", "4"])


class BlockChunkTests(SimpleTestCase):
    def test_exact_multiple(self):
        self.assertEqual(block_chunk_sizes(30, 15), [15, 15])

    def test_ragged_last_block(self):
        self.assertEqual(block_chunk_sizes(20, 15), [15, 5])

    def test_under_one_block(self):
        self.assertEqual(block_chunk_sizes(10, 15), [10])

    def test_no_row_limit_keeps_one_block(self):
        self.assertEqual(block_chunk_sizes(30, 0), [30])


class BlockLayoutTests(SimpleTestCase):
    def test_live_five_block_layout(self):
        blocks = omr_blocks(EXAM)
        self.assertEqual(
            [(b["key"], b["subject"], b["start"], b["end"]) for b in blocks],
            [
                ("block_1", "Bangla", 1, 15),
                ("block_2", "English", 16, 30),
                ("block_3", "General Knowledge", 31, 45),
                ("block_4", "General Knowledge", 46, 60),
                ("block_5", "Elective English", 61, 75),
            ],
        )

    def test_subject_grouping_adds_gk_blocks_back_together(self):
        subjects = omr_subjects_of(omr_blocks(EXAM))
        self.assertEqual(
            [s["subject"] for s in subjects],
            ["Bangla", "English", "General Knowledge", "Elective English"],
        )
        gk = subjects[2]
        self.assertEqual(gk["blockKeys"], ["block_3", "block_4"])
        self.assertEqual(gk["totalQuestions"], 30)
        self.assertEqual((gk["start"], gk["end"]), (31, 60))

    def test_start_continues_when_not_declared(self):
        # No startingNumber anywhere: each subject picks up where the last ended.
        exam = {
            **EXAM,
            "subjects": [
                {"subject": "One", "totalQuestions": 15},
                {"subject": "Two", "totalQuestions": 30},
                {"subject": "Three", "totalQuestions": 15},
            ],
        }
        self.assertEqual(
            [(b["subject"], b["start"], b["end"]) for b in omr_blocks(exam)],
            [
                ("One", 1, 15),
                ("Two", 16, 30),
                ("Two", 31, 45),
                ("Three", 46, 60),
            ],
        )

    def test_declared_start_drives_both_sheet_and_grading(self):
        # Bangla deliberately starts at 5, so the sheet prints 5-19 and the
        # marks are counted from the same numbers.
        exam = {
            **EXAM,
            "subjects": [
                {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 5},
                {"subject": "English", "totalQuestions": 15, "startingNumber": 20},
                {"subject": "GK", "totalQuestions": 30, "startingNumber": 35},
            ],
        }
        self.assertEqual(
            [(b["key"], b["start"], b["end"]) for b in omr_blocks(exam)],
            [
                ("block_1", 5, 19),
                ("block_2", 20, 34),
                ("block_3", 35, 49),
                ("block_4", 50, 64),
            ],
        )

    def test_a_blank_start_carries_on_from_the_previous_block(self):
        exam = {
            **EXAM,
            "subjects": [
                {"subject": "Bangla", "totalQuestions": 15},
                {"subject": "English", "totalQuestions": 15},
                {"subject": "GK", "totalQuestions": 30},
            ],
        }
        self.assertEqual(
            [(b["key"], b["start"], b["end"]) for b in omr_blocks(exam)],
            [
                ("block_1", 1, 15),
                ("block_2", 16, 30),
                ("block_3", 31, 45),
                ("block_4", 46, 60),
            ],
        )

    def test_a_declared_start_is_taken_at_face_value_even_backwards(self):
        # The starting number is the question number printed on that block, so
        # reading it as a hint and sliding it forward made the field useless.
        exam = {
            **EXAM,
            "subjects": [
                {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 1},
                {"subject": "English", "totalQuestions": 15, "startingNumber": 3},
                {"subject": "GK", "totalQuestions": 30, "startingNumber": 90},
            ],
        }
        self.assertEqual(
            [(b["key"], b["start"], b["end"]) for b in omr_blocks(exam)],
            [
                ("block_1", 1, 15),
                ("block_2", 3, 17),
                ("block_3", 90, 104),
                ("block_4", 105, 119),
            ],
        )

    def test_a_split_subject_gets_a_sub_block_with_its_own_start(self):
        exam = {
            **EXAM,
            "subjects": [
                {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 1},
                {
                    "subject": "GK",
                    "totalQuestions": 30,
                    "startingNumber": 31,
                    "subBlockStarts": [200],
                },
            ],
        }
        self.assertEqual(
            [(b["key"], b["start"], b["end"]) for b in omr_blocks(exam)],
            [
                ("block_1", 1, 15),
                ("block_2", 31, 45),
                ("block_3", 200, 214),
            ],
        )

    def test_a_blank_sub_block_start_carries_on_from_the_block_above(self):
        exam = {
            **EXAM,
            "subjects": [
                {
                    "subject": "GK",
                    "totalQuestions": 30,
                    "startingNumber": 31,
                    "subBlockStarts": [0],
                },
            ],
        }
        self.assertEqual(
            [(b["key"], b["start"], b["end"]) for b in omr_blocks(exam)],
            [
                ("block_1", 31, 45),
                ("block_2", 46, 60),
            ],
        )

    def test_a_single_subject_splits_when_it_outgrows_the_block_height(self):
        exam = {**EXAM, "subjects": [{"subject": "Only", "totalQuestions": 30}]}
        self.assertEqual(
            [(b["key"], b["start"], b["end"]) for b in omr_blocks(exam)],
            [
                ("block_1", 1, 15),
                ("block_2", 16, 30),
            ],
        )

    def test_a_single_subject_stays_whole_when_no_block_height_is_set(self):
        exam = {
            "rows": 0,
            "subjects": [{"subject": "Only", "totalQuestions": 30, "startingNumber": 1}],
        }
        blocks = omr_blocks(exam)
        self.assertEqual(len(blocks), 1)
        self.assertEqual((blocks[0]["start"], blocks[0]["end"]), (1, 30))


class AnswerBlockTests(SimpleTestCase):
    def test_round_trip_with_padding(self):
        stored = build_answer_blocks(
            EXAM, {1: ["4"], 2: ["2-4"], 3: ["1"]}, {"roll": 12, "set": "A", "exam_id": "omr_x"}
        )
        self.assertEqual(stored["answer_block"]["multiple_answer"], "yes")
        # Unanswered questions keep their slot so the sheet still lines up.
        self.assertEqual(
            stored["answer_block"]["block_1"]["answer"], ["4", "2-4", "1"] + [""] * 12
        )
        for block in omr_blocks(EXAM):
            self.assertEqual(len(stored["answer_block"][block["key"]]["answer"]), block["count"])
        back, meta = flatten_answer_blocks(EXAM, stored)
        self.assertEqual(back, {1: ["4"], 2: ["2", "4"], 3: ["1"]})
        self.assertEqual(meta["roll"], 12)
        self.assertEqual(meta["set"], "A")

    def test_short_input_array_is_padded_on_read(self):
        stored = {
            "answer_block": {"block_1": {"subject": "Bangla", "answer": ["1", "2"]}},
        }
        flat, _ = flatten_answer_blocks(EXAM, stored)
        self.assertEqual(flat, {1: ["1"], 2: ["2"]})

    def test_block_from_another_subject_is_ignored(self):
        # A stale sheet whose block_3 names a different subject must not be
        # graded against the General Knowledge key.
        stored = build_answer_blocks(EXAM, {31: ["3"]})
        stored["answer_block"]["block_3"]["subject"] = "Something Else"
        flat, _ = flatten_answer_blocks(EXAM, stored)
        self.assertNotIn(31, flat)

    def test_garbage_input_is_tolerated(self):
        self.assertEqual(flatten_answer_blocks(EXAM, None)[0], {})
        self.assertEqual(flatten_answer_blocks(EXAM, {"answer_block": "nope"})[0], {})
        self.assertEqual(flatten_answer_blocks(EXAM, {"answer_block": {"block_1": 5}})[0], {})


    def test_a_model_instance_is_rejected_with_a_useful_message(self):
        # The answer-key save path used to hand the model straight in here and
        # blow up with an AttributeError deep inside. The dict from
        # exam_dict_of() is what the block height comes from.
        class FakeExam:
            subjects = [{"subject": "Bangla", "totalQuestions": 15}]

        with self.assertRaises(TypeError) as ctx:
            omr_blocks(FakeExam())
        self.assertIn("exam_dict_of", str(ctx.exception))

    def test_a_single_subject_exam_is_one_block(self):
        exam = {
            **EXAM,
            "subjects": [{"subject": "Only Subject", "totalQuestions": 15, "startingNumber": 1}],
        }
        self.assertEqual(
            [(b["key"], b["start"], b["end"]) for b in omr_blocks(exam)],
            [("block_1", 1, 15)],
        )


# omt_007 exactly as the admin has it saved: every subject restarts at 1, so all
# four share question numbers 1-15 and only General Knowledge's second half
# (16-30) is unique. This is the layout that made a Bangla-only save fill in
# every other subject.
OVERLAPPING = {
    **EXAM,
    "subjects": [
        {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 1},
        {"subject": "English", "totalQuestions": 15, "startingNumber": 1},
        {
            "subject": "General Knowledge",
            "totalQuestions": 30,
            "startingNumber": 1,
            "subBlockStarts": [16],
        },
        {"subject": "Elective English", "totalQuestions": 15, "startingNumber": 1},
    ],
}


class OverlappingNumberingTests(SimpleTestCase):
    """Saving one subject must not write that subject's answers onto the others."""

    def test_saving_one_subject_leaves_the_others_alone(self):
        # The client sends the whole sheet, but a per-subject save means only the
        # edited subject's blocks are filled and the rest are absent. Bangla has
        # answers on questions 1 and 2.
        incoming = {
            "answer_name": "",
            "exam_id": "omr_x",
            "roll": 28,
            "set": "1",
            "answer_block": {
                "multiple_answer": "yes",
                "block_1": {"subject": "Bangla", "answer": ["2", "3"] + [""] * 13},
            },
        }

        bangla_keys = blocks_of_subjects(omr_blocks(OVERLAPPING), ["Bangla"])
        saved = rebuild_edited_blocks(OVERLAPPING, incoming, bangla_keys)

        self.assertEqual(saved["answer_block"]["block_1"]["answer"][0:2], ["2", "3"])
        # The subjects that were never on screen stay absent rather than being
        # stamped with Bangla's bubbles.
        self.assertNotIn("block_2", saved["answer_block"])
        self.assertNotIn("block_3", saved["answer_block"])
        self.assertNotIn("block_5", saved["answer_block"])

    def test_a_split_subject_is_saved_across_all_of_its_blocks(self):
        gk_keys = blocks_of_subjects(omr_blocks(OVERLAPPING), ["General Knowledge"])
        self.assertEqual(gk_keys, ["block_3", "block_4"])

        incoming = build_answer_blocks(OVERLAPPING, {1: ["1"], 16: ["2"]})
        saved = rebuild_edited_blocks(OVERLAPPING, incoming, gk_keys)

        self.assertEqual(saved["answer_block"]["block_3"]["answer"][0], "1")
        self.assertEqual(saved["answer_block"]["block_4"]["answer"][0], "2")

    def test_a_full_sheet_evaluation_scores_each_subject_against_its_own_key(self):
        exam = {
            **OVERLAPPING,
            "answerKeys": {
                "1": {
                    "multiple_answer": "yes",
                    "block_1": {"subject": "Bangla", "answer": ["1"] * 15},
                    "block_2": {"subject": "English", "answer": ["2"] * 15},
                    "block_3": {"subject": "General Knowledge", "answer": ["3"] * 15},
                    "block_4": {"subject": "General Knowledge", "answer": ["4"] * 15},
                    "block_5": {"subject": "Elective English", "answer": ["1"] * 15},
                }
            },
        }
        # The student filled Bangla only: option "1" on its fifteen bubbles.
        # English, General Knowledge and Elective English are blank.
        incoming = {
            "answer_name": "",
            "exam_id": "omr_x",
            "roll": 28,
            "set": "1",
            "answer_block": {
                "multiple_answer": "yes",
                "block_1": {"subject": "Bangla", "answer": ["1"] * 15},
            },
        }
        result = evaluate_omr_mark(
            exam,
            {"questionSet": "1", "answers": incoming, "editedSubjects": ["Bangla"]},
        )

        # Only Bangla scores. The other subjects are unanswered, not filled with
        # Bangla's correct answers — the bug this all started from.
        self.assertEqual(result["correctCount"], 15)
        self.assertEqual(result["wrongCount"], 0)
        self.assertEqual(result["subjectMarks"]["Bangla"]["correctCount"], 15)
        self.assertEqual(result["subjectMarks"]["English"]["correctCount"], 0)
        self.assertEqual(result["subjectMarks"]["Elective English"]["correctCount"], 0)
        self.assertEqual(result["subjectMarks"]["General Knowledge"]["correctCount"], 0)
        # And the stored sheet only carries the block that was filled in.
        stored = result["answers"]["answer_block"]
        self.assertEqual(stored["block_1"]["answer"][0], "1")
        self.assertNotIn("block_2", stored)
        self.assertNotIn("block_3", stored)
        self.assertNotIn("block_5", stored)


class KeyBlockTests(SimpleTestCase):
    def test_round_trip(self):
        key = build_key_blocks(EXAM, {1: ["1"], 46: ["3"]})
        self.assertEqual(key["block_1"]["answer"][0], "1")
        self.assertEqual(key["block_1"]["answer"][1], "")
        self.assertEqual(key["block_4"]["answer"][0], "3")
        flat, has = flatten_key_blocks(EXAM, key, "1")
        self.assertEqual(flat, {1: ["1"], 46: ["3"]})
        self.assertTrue(has)

    def test_empty_key_reports_no_key(self):
        flat, has = flatten_key_blocks(EXAM, build_key_blocks(EXAM, {}), "1")
        self.assertEqual(flat, {})
        self.assertFalse(has)


class GradingTests(SimpleTestCase):
    def _exam_with_key(self, key_answers):
        return {**EXAM, "answerKeys": {"1": build_key_blocks(EXAM, key_answers)}}

    def test_subject_wise_aggregation_spans_both_gk_blocks(self):
        exam = self._exam_with_key({1: ["1", "2"], 31: ["3"], 46: ["4"]})
        sheet = build_answer_blocks(EXAM, {1: ["1", "2"], 31: ["3"], 46: ["1"]})
        result = evaluate_omr_mark(exam, {"answers": sheet, "questionSet": "1"})
        # Q1 both bubbles right, Q31 right, Q46 picked 1 against a key of 4.
        self.assertEqual(result["correctCount"], 2)
        self.assertEqual(result["wrongCount"], 1)
        gk = result["subjectMarks"]["General Knowledge"]
        self.assertEqual(gk["correctCount"], 1)
        self.assertEqual(gk["wrongCount"], 1)
        self.assertEqual(gk["totalMarks"], 30)
        # 1 correct x1 minus 1 wrong x0.25
        self.assertEqual(gk["marksObtained"], 0.75)
        # Untouched subjects still appear, at zero.
        self.assertEqual(result["subjectMarks"]["English"]["marksObtained"], 0)
        self.assertEqual(result["subjectMarks"]["Elective English"]["marksObtained"], 0)

    def test_evaluated_answers_are_stored_in_block_shape(self):
        exam = self._exam_with_key({1: ["1"]})
        sheet = build_answer_blocks(EXAM, {1: ["1"]})
        result = evaluate_omr_mark(exam, {"answers": sheet, "questionSet": "1"})
        stored = result["answers"]
        self.assertIn("answer_block", stored)
        self.assertEqual(stored["answer_block"]["block_1"]["answer"][0], "1")
        self.assertEqual(len(stored["answer_block"]["block_5"]["answer"]), 15)

    def test_question_details_cover_every_question(self):
        exam = self._exam_with_key({1: ["1"]})
        sheet = build_answer_blocks(EXAM, {1: ["1"]})
        result = evaluate_omr_mark(exam, {"answers": sheet, "questionSet": "1"})
        details = result["questionDetails"]
        self.assertEqual(len(details), 75)
        self.assertEqual(details["1"]["status"], "correct")
        self.assertEqual(details["2"]["reason"], "no_key")

    def test_multi_answer_question_scores_partial_selection_as_correct(self):
        # Multiple is on, so ticking one of two correct bubbles is correct.
        exam = self._exam_with_key({1: ["1", "2"]})
        sheet = build_answer_blocks(EXAM, {1: ["1"]})
        result = evaluate_omr_mark(exam, {"answers": sheet, "questionSet": "1"})
        self.assertEqual(result["questionDetails"]["1"]["status"], "correct")
        self.assertEqual(result["questionDetails"]["1"]["reason"], "partial")

    def test_answer_key_absent_marks_everything_skipped(self):
        result = evaluate_omr_mark({**EXAM, "answerKeys": {}}, {"answers": {}, "questionSet": "1"})
        self.assertEqual(result["skippedCount"], 75)
        self.assertEqual(result["marksObtained"], 0)


class CsvAnswersCellTests(SimpleTestCase):
    """The CSV ``answers`` cell holds a JSON object, so quoting has to survive."""

    def test_plain_fields_are_untouched(self):
        self.assertEqual(
            split_csv_line("15,John Doe,1,scan.json"),
            ["15", "John Doe", "1", "scan.json"],
        )

    def test_quoted_field_keeps_its_commas(self):
        self.assertEqual(
            split_csv_line('15,John,"a, b, c"'),
            ["15", "John", "a, b, c"],
        )

    def test_doubled_quotes_inside_a_json_cell_survive_as_one(self):
        cell = json.dumps({"answer_block": {"block_1": {"answer": ["1", "2-4", ""]}}})
        line = "15,John,1,%s" % '"%s"' % cell.replace('"', '""')
        parts = split_csv_line(line)

        self.assertEqual(len(parts), 4)
        self.assertEqual(json.loads(parts[3]), json.loads(cell))
        self.assertIn('"', parts[3])

    def test_an_empty_quoted_cell_stays_empty(self):
        self.assertEqual(split_csv_line('17,Bob,1,,""'), ["17", "Bob", "1", "", ""])


class MigrationKeyConversionTests(SimpleTestCase):
    """The block migration reads data it cannot get back, so it is tested here.

    Imported by path because the module name starts with a digit.
    """

    def setUp(self):
        module = import_module("exams.migrations.0011_backfill_omr_blocks")
        self.convert = module._convert_key_container
        self.restore = module._restore_key_container

    def test_split_subject_reads_its_second_block_from_the_second_half(self):
        # The old key numbers 1-30 across the whole General Knowledge subject,
        # so questions 16-30 must land in block_4, not restart at 1 in it.
        subjects = [
            {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 1},
            {"subject": "English", "totalQuestions": 15, "startingNumber": 16},
            {"subject": "General Knowledge", "totalQuestions": 30, "startingNumber": 31},
        ]
        container = {
            "Bangla": "1-1",
            "General Knowledge": ", ".join(f"{q}-{q % 4 + 1}" for q in range(1, 31)),
        }
        converted = self.convert(subjects, container, 15, True)

        self.assertEqual(converted["block_3"]["answer"][0], "2")  # local 1  -> Q31
        self.assertEqual(converted["block_4"]["answer"][0], "1")  # local 16 -> Q46
        self.assertEqual(converted["block_4"]["answer"][14], "3")  # local 30 -> Q60

    def test_a_subject_without_a_key_still_reserves_its_block(self):
        # English has no key. Its block must still exist, or General Knowledge
        # would be written to block_2 and graded against block_3's numbering.
        subjects = [
            {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 1},
            {"subject": "English", "totalQuestions": 15, "startingNumber": 16},
            {"subject": "General Knowledge", "totalQuestions": 30, "startingNumber": 31},
        ]
        converted = self.convert(subjects, {"General Knowledge": "1-3"}, 15, True)

        self.assertEqual(converted["block_2"], {"subject": "English", "answer": [""] * 15})
        self.assertEqual(converted["block_3"]["answer"][0], "3")
        self.assertEqual(converted["block_4"]["subject"], "General Knowledge")

    def test_default_starting_number_of_one_keeps_the_printed_order(self):
        # Every template subject carries a 1 by default, which must not stack all
        # four subjects on question 1.
        subjects = [
            {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 1},
            {"subject": "English", "totalQuestions": 15, "startingNumber": 1},
            {"subject": "General Knowledge", "totalQuestions": 30, "startingNumber": 1},
            {"subject": "Elective English", "totalQuestions": 15, "startingNumber": 1},
        ]
        converted = self.convert(subjects, {"Bangla": "1-1"}, 15, True)
        self.assertEqual(
            [(k, v["subject"]) for k, v in converted.items() if k.startswith("block_")],
            [
                ("block_1", "Bangla"),
                ("block_2", "English"),
                ("block_3", "General Knowledge"),
                ("block_4", "General Knowledge"),
                ("block_5", "Elective English"),
            ],
        )

    def test_round_trip_restores_the_local_numbering(self):
        subjects = [
            {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 1},
            {"subject": "General Knowledge", "totalQuestions": 30, "startingNumber": 16},
        ]
        gk = ", ".join(f"{q}-{q % 4 + 1}" for q in range(1, 31))
        original = {"Bangla": "1-1, 2-2", "General Knowledge": gk}

        restored = self.restore(self.convert(subjects, original, 15, True))
        self.assertEqual(restored["Bangla"], "1-1, 2-2")
        self.assertEqual(restored["General Knowledge"], gk)


class SubBlockStartMigrationTests(SimpleTestCase):
    """The numbering repair rewrites live sheets, so it is pinned here."""

    def setUp(self):
        module = import_module("exams.migrations.0012_omr_sub_block_starts")
        self.plan = module.plan_numbering

    def test_the_old_default_of_one_is_repaired_into_real_positions(self):
        # Every subject was stored with a 1 by default, which under the new
        # authoritative rule would stack all four on question 1. A colliding
        # start is the tell that it was never really chosen.
        subjects = [
            {"subject": "Bangla", "totalQuestions": 15, "startingNumber": 1},
            {"subject": "English", "totalQuestions": 15, "startingNumber": 1},
            {"subject": "General Knowledge", "totalQuestions": 30, "startingNumber": 1},
            {"subject": "Elective English", "totalQuestions": 15, "startingNumber": 1},
        ]
        self.assertEqual(
            self.plan(subjects, 15),
            [
                (1, []),
                (16, []),
                (31, [46]),
                (61, []),
            ],
        )

    def test_nothing_declared_numbers_the_sheet_straight_through(self):
        subjects = [
            {"subject": "A", "totalQuestions": 15},
            {"subject": "B", "totalQuestions": 30},
            {"subject": "C", "totalQuestions": 15},
        ]
        self.assertEqual(self.plan(subjects, 15), [(1, []), (16, [31]), (46, [])])

    def test_a_genuinely_chosen_start_is_left_alone(self):
        subjects = [
            {"subject": "A", "totalQuestions": 15, "startingNumber": 1},
            {"subject": "B", "totalQuestions": 15, "startingNumber": 40},
            {"subject": "C", "totalQuestions": 30, "startingNumber": 100},
        ]
        self.assertEqual(self.plan(subjects, 15), [(1, []), (40, []), (100, [115])])

    def test_a_sub_block_never_lands_on_top_of_its_own_subject(self):
        # The sub-block start is a block after the main one, not a repeat of it.
        subjects = [{"subject": "B", "totalQuestions": 30, "startingNumber": 16}]
        self.assertEqual(self.plan(subjects, 15), [(16, [31])])
