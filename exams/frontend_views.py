"""Frontend-facing results + OMR API (bare routes, envelope-wrapped)."""

import copy
import json
from datetime import datetime, timezone

from django.db import transaction
from django.db.models import Count, F, Prefetch, Q
from django.db.models.functions import Coalesce
from rest_framework import serializers, status as http_status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet

from academics.models import Batch, Unit, Subject
from core.api import EnvelopeMixin, as_date_iso, as_datetime_iso, ok
from core.permissions import ModuleGatePermission
from students.models import Student, StudentSubject, student_pks

# Imported here rather than at module scope so `exams` does not depend on `sms`
# being importable first. The call itself is cheap and only runs on the two paths
# that write marks.
from sms.result_sms import auto_send

from .enrichment import (
    build_key_map_for_set,
    clean_sub_block_starts,
    decimal_to_number,
    enrich_result_record,
    evaluate_omr_mark,
    grade_for,
    paper_config_from,
    omr_subject_segments,
    result_subject_configs,
    result_totals,
    split_csv_line,
    to_number,
)
from .models import (
    Exam,
    OmrMark,
    OmrRefusedAction,
    ExamTemplate,
    ExamTemplateSubject,
    ResultEntry,
)
from .omr_blocks import (
    block_keys,
    build_answer_blocks,
    build_key_blocks,
    flatten_answer_blocks,
    flatten_key_blocks,
    normalise_set,
    omr_blocks,
    parse_option_value,
    template_option_labels,
)
from .permissions import IsAdminOrSuperadmin

OMR_STATUS_MAP = {"Upcoming": "active", "Ongoing": "published", "Completed": "completed"}
OMR_STATUS_MAP_REV = {"active": "Upcoming", "published": "Ongoing", "completed": "Completed", "draft": "Upcoming"}
OMR_TYPE_MAP = {"MCQ": "mcq", "Written": "written", "MCQ & Written": "combined"}
OMR_TYPE_MAP_REV = {"mcq": "MCQ", "written": "Written", "combined": "MCQ & Written"}


def result_base_dict(result):
    """Render an exam as a result.

    The result and the exam are the same row now, so the exam's own id is the
    result id. The field names below are the ones the frontend has always read.
    """
    subject = result.subject_name or result.subject
    return {
        "id": result.pk,
        "examName": result.exam_name,
        "examDate": as_date_iso(result.exam_date),
        "unitId": result.unit.public_id if result.unit else "",
        "batchId": result.batch.public_id if result.batch else "",
        # The template is a foreign key, so it is reported as its own id rather
        # than as a name buried inside paperConfig.
        "templateId": result.template_id,
        "subject": subject,
        "fullMarks": decimal_to_number(result.total_marks),
        "passMarks": decimal_to_number(result.pass_marks),
        "mcqFullMarks": decimal_to_number(result.total_mcq_marks),
        "mcqPassMarks": decimal_to_number(result.mcq_pass_marks),
        "writtenFullMarks": decimal_to_number(result.total_written_marks),
        "writtenPassMarks": decimal_to_number(result.written_pass_marks),
        "passRule": result.pass_rule,
        "paperConfig": result.paper_config or {},
        "entries": [
            {
                "studentId": str(e.student_id) if e.student_id else None,
                "studentName": e.student_name or e.student.name,
                "mcqMarks": decimal_to_number(e.mcq_marks),
                "writtenMarks": decimal_to_number(e.written_marks),
                "marksObtained": decimal_to_number(e.marks_obtained),
                "remarks": e.remarks,
                "subjectMarks": e.subject_marks or {},
            }
            for e in result.entries.select_related("student")
        ],
        "status": "approved" if result.status == "published" else "pending",
        "publishedAt": as_datetime_iso(result.published_at),
        "createdAt": as_datetime_iso(result.created_at),
        "updatedAt": as_datetime_iso(result.updated_at),
    }


def blank_entry_payloads(students, split):
    """Zero-mark entry payloads for students that have no entry yet."""

    return [
        (
            {
                "studentId": str(s.pk),
                "studentName": s.name,
                "mcqMarks": 0,
                "writtenMarks": 0,
                "marksObtained": 0,
                "remarks": "",
            }
            if split
            else {
                "studentId": str(s.pk),
                "studentName": s.name,
                "marksObtained": 0,
                "remarks": "",
            }
        )
        for s in students
    ]


def exam_scope(unit, batch):
    """Active students covered by an exam.

    A blank ``batch`` means the exam applies to every batch of the class/unit,
    so the roster is the whole class instead of ``batch_id IS NULL``.
    """

    qs = Student.objects.filter(unit=unit, status="active")
    if batch is not None:
        qs = qs.filter(batch=batch)
    return qs


def resolve_exam_scope(payload):
    """Validates unitId/batchId and returns ``(unit, batch, error)``.

    ``batch is None`` means "all batches in this class/unit".
    """

    unit = Unit.objects.filter(
        public_id=str(payload.get("unitId") or "").strip()
    ).first()
    if not unit:
        return None, None, "Class not found."

    batch_id = str(payload.get("batchId") or "").strip()
    if not batch_id:
        return unit, None, None

    batch = Batch.objects.filter(public_id=batch_id).first()
    if not batch:
        return None, None, "Batch not found."
    if batch.unit_id != unit.id:
        return None, None, "Batch does not belong to this class."
    return unit, batch, None


class ResultViewSet(EnvelopeMixin, ModelViewSet):
    # The result is the exam, so this is a view over exams that carry a class.
    queryset = Exam.objects.select_related(
        "unit", "batch"
    ).prefetch_related("entries__student")
    lookup_field = "pk"

    def get_queryset(self):
        qs = self.queryset.all()
        params = self.request.query_params
        if params.get("unitId"):
            qs = qs.filter(unit__public_id=params["unitId"])
        if params.get("batchId"):
            qs = qs.filter(batch__public_id=params["batchId"])
        if params.get("subject"):
            # The subject list is read off the template, so the filter has to
            # join through it. Filtering on Exam.subject would raise, because
            # that is a property and not a column.
            qs = qs.filter(template__subjects__subject__icontains=params["subject"])
        if params.get("status"):
            qs = qs.filter(
                status="published" if params["status"] == "approved" else "draft"
            )
        if params.get("studentId"):
            qs = qs.filter(entries__student_id__in=student_pks([params["studentId"]]))
        return qs.order_by("-created_at").distinct()

    def _payload_dict(self, result):
        return enrich_result_record(result_base_dict(result))

    def list(self, request, *args, **kwargs):
        data = [self._payload_dict(r) for r in self.get_queryset()]
        return ok(data, message="Results retrieved")

    def retrieve(self, request, *args, **kwargs):
        result = self.get_object()
        return ok(self._payload_dict(result), message="Result retrieved")

    def _save_entries(
        self, result, entries, split, multi_subject, subject_configs, replace=True
    ):
        # A malformed payload used to wipe the roster: the replace delete ran
        # first and any failure afterwards (e.g. entries sent as a dict, whose
        # keys are strings) left the result with no entries at all, because
        # nothing rolled the delete back. Reject the bad shape, then swap inside
        # one transaction so marks can never be lost to a bad request.
        if entries is not None and not isinstance(entries, list):
            raise ValidationError({"entries": "Expected a list of result entries."})
        for entry in entries or []:
            if not isinstance(entry, dict):
                raise ValidationError({"entries": "Each result entry must be an object."})
        with transaction.atomic():
            if replace:
                ResultEntry.objects.filter(result=result).delete()
            resolved = []
            for entry in entries or []:
                student = Student.find(entry.get("studentId", ""))
                if not student:
                    continue
                resolved.append((entry, student))
            from exams.enrichment import taken_subjects_by_student

            taken_map = taken_subjects_by_student([s.pk for _, s in resolved])
            for entry, student in resolved:
                marks = to_number(entry.get("marksObtained"))
                if entry.get("mcqMarks") is not None or entry.get("writtenMarks") is not None:
                    marks = to_number(entry.get("mcqMarks")) + to_number(entry.get("writtenMarks"))
                defaults = {
                    "student_name": entry.get("studentName") or student.name,
                    "mcq_marks": to_number(entry.get("mcqMarks")),
                    "written_marks": to_number(entry.get("writtenMarks")),
                    "marks_obtained": marks,
                    "remarks": entry.get("remarks") or "",
                }
                if multi_subject:
                    # Only the student's own subjects get a row. Zero-filling
                    # every exam subject used to stamp 0s onto papers a student
                    # never sat, and the card then printed those zeros.
                    taken = taken_map.get(str(student.pk))
                    cfgs = (
                        [c for c in subject_configs if c["subject"] in taken]
                        if taken
                        else subject_configs
                    )
                    rebuilt = {}
                    for cfg in cfgs:
                        s = (entry.get("subjectMarks") or {}).get(cfg["subject"]) or {}
                        rebuilt[cfg["subject"]] = {
                            "mcqMarks": to_number(s.get("mcqMarks")),
                            "writtenMarks": to_number(s.get("writtenMarks")),
                            "marksObtained": to_number(s.get("marksObtained")),
                            "fullMarks": to_number(s.get("fullMarks")),
                            "passMarks": to_number(s.get("passMarks")),
                            "mcqFullMarks": to_number(s.get("mcqFullMarks")),
                            "mcqPassMarks": to_number(s.get("mcqPassMarks")),
                            "writtenFullMarks": to_number(s.get("writtenFullMarks")),
                            "writtenPassMarks": to_number(s.get("writtenPassMarks")),
                            "remarks": s.get("remarks") or "",
                            "grade": s.get("grade") or "",
                            "isPassing": bool(s.get("isPassing")),
                        }
                    defaults["subject_marks"] = rebuilt
                ResultEntry.objects.create(result=result, student=student, **defaults)

    def _resolve_template(self, payload):
        """The template the payload names, by its numeric id.

        Templates are referred to by id now rather than by a name kept inside
        paperConfig, so the link is resolved against the real row and an unknown
        or absent id simply leaves the exam without a paper.
        """
        raw = payload.get("templateId")
        if raw in (None, ""):
            return None
        return ExamTemplate.objects.filter(pk=raw).first()

    def _apply_paper_config(self, payload, exam):
        """Point the exam at its template and stamp on what the sitting owns.

        Subjects, question counts, pass rules and the sheet geometry are no
        longer copied onto the exam; those are read live off the template. What
        is written here is the name, the date, the template link, the set count
        and the two mark totals - the totals being a snapshot, so that a
        result's total cannot drift when the template is edited after the paper
        was sat.
        """
        exam.exam_name = str(payload.get("examName") or exam.exam_name or "")
        exam.exam_date = payload.get("examDate") or as_date_iso(exam.exam_date)
        if "templateId" in payload:
            exam.template = self._resolve_template(payload)
        # How many copies of the paper this exam prints is the exam's own, not
        # the template's: a template's omr_set is the layout it offers, while
        # this is what was actually sat and graded, and the two are allowed to
        # differ. The form sends it inside paperConfig, and it used to be
        # dropped here, which left every exam on the model default of 1 no
        # matter what the Answer sets field said. A top-level key is accepted
        # too, since the OMR endpoint sends it there.
        if "totalSets" in payload:
            exam.total_sets = to_number(payload.get("totalSets")) or 1
        else:
            cfg = paper_config_from(payload)
            if cfg:
                exam.total_sets = cfg["totalSets"] or 1
        exam.capture_paper_totals()
        exam.save()

    def _upsert_exam_filter(self, exam_name):
        from core.models import FilterOption

        if not exam_name:
            return
        if not FilterOption.objects.filter(category="exam", value=exam_name).exists():
            FilterOption.objects.get_or_create(
                category="exam", value=exam_name, defaults={"label": exam_name}
            )

    def create(self, request, *args, **kwargs):
        payload = request.data
        unit, batch, scope_error = resolve_exam_scope(payload)
        if scope_error:
            return Response(
                {"success": False, "message": scope_error, "errors": {}},
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        # Only what belongs to the sitting is written: the name, the date, who
        # sat it, the paper it was printed from and the status. Subjects, marks,
        # pass marks and the sheet geometry are not columns - they are read off
        # the template, and the two mark totals are stamped on below as the
        # snapshot of what that paper was worth when it was sat.
        exam = Exam.objects.create(
            exam_name=str(payload.get("examName") or ""),
            exam_date=as_date_iso(payload.get("examDate")) or None,
            unit=unit,
            batch=batch,
            template=self._resolve_template(payload),
            status="active",
        )
        self._apply_paper_config(payload, exam)

        # A template says whether the paper is split into an MCQ half and a
        # written half. Without one there is no paper, so the marks typed on the
        # payload are all there is to go on.
        if exam.template_id:
            split = exam.type == Exam.Type.COMBINED
        else:
            totals = result_totals(payload)
            split = bool(totals["mcqFull"] or totals["writtenFull"])

        paper_config = paper_config_from(payload)
        subject_configs = result_subject_configs({"paperConfig": paper_config or {}})
        multi_subject = len(subject_configs) > 1
        entry_payloads = payload.get("entries") or []
        if not entry_payloads:
            entry_payloads = blank_entry_payloads(exam_scope(unit, batch), split)
        self._save_entries(exam, entry_payloads, split, multi_subject, subject_configs)
        self._upsert_exam_filter(exam.exam_name)
        return ok(self._payload_dict(exam), message="Result created", status=201)

    def update(self, request, *args, **kwargs):
        exam = self.get_object()
        if exam.status == "published":
            return Response(
                {"success": False, "message": "Approved results cannot be changed", "errors": {}},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        payload = request.data
        scope_changed = False
        if "unitId" in payload or "batchId" in payload:
            unit, batch, scope_error = resolve_exam_scope(
                {
                    "unitId": payload.get("unitId", exam.unit.public_id),
                    "batchId": payload.get("batchId", ""),
                }
            )
            if scope_error:
                return Response(
                    {"success": False, "message": scope_error, "errors": {}},
                    status=http_status.HTTP_400_BAD_REQUEST,
                )
            scope_changed = (
                unit.id != exam.unit_id or
                (batch.id if batch else None) != (exam.batch_id if exam.batch else None)
            )
            exam.unit = unit
            exam.batch = batch
        merged = {**result_base_dict(exam), **payload}
        totals = result_totals(merged)
        split = bool(totals["mcqFull"] or totals["writtenFull"])
        for key, value in payload.items():
            if key in ("entries", "paperConfig", "id", "examDate", "createdAt", "updatedAt"):
                continue
            if key in ("unitId", "batchId", "subject"):
                continue
            # The paper is no longer a column: its marks, subjects and layout
            # are read off the template, so accepting them here would only
            # raise, and would shadow the template if it did not.
            if key in DERIVED_FROM_TEMPLATE:
                continue
            setattr(exam, key, value)
        if payload.get("examDate"):
            exam.exam_date = payload["examDate"]
        # The set count is the exam's own, never the template's. On edit it
        # arrives inside paperConfig, which the loop above skips because the
        # rest of that config is the template's to answer for.
        if "totalSets" in payload:
            exam.total_sets = to_number(payload.get("totalSets")) or 1
        else:
            cfg = paper_config_from(payload)
            if cfg:
                exam.total_sets = cfg["totalSets"] or 1
        if "templateId" in merged:
            exam.template = self._resolve_template(merged)
            # Pointing the exam at a different paper means the snapshot of what
            # that paper was worth has to be taken again, or the totals would
            # describe the template it used to point at.
            exam.capture_paper_totals()
        exam.save()
        # result_subject_configs reads the "paperConfig" key, so the config has
        # to be wrapped. Passing the bare config made it resolve to no
        # subjects, so every per-subject mark sent on save was silently dropped
        # and multi-subject result cards lost their marks and pass columns.
        subject_configs = result_subject_configs({"paperConfig": exam.paper_config or {}})
        multi_subject = len(subject_configs) > 1
        # A re-scope rewrites the roster rather than entering any marks, so it
        # texts nobody: reading it as new marks for a student would mean a
        # guardian is told a result that nobody entered. `auto_sms` stays None
        # for that reason, and for a save that changed neither marks nor scope.
        auto_sms = None
        if "entries" in payload:
            self._save_entries(exam, payload["entries"], split, multi_subject, subject_configs)
            # Marks entered by hand are the other route a result can arrive by,
            # and on a combined paper this is the one that completes the total, so
            # this is where such a student gets texted. Narrowed to the students
            # in this save: entering one child's script says nothing about the
            # rest, and texting the whole class on one entry would be a rule
            # nobody asked for.
            auto_sms = auto_send(
                exam,
                student_ids=[
                    str(entry.get("studentId") or "") for entry in payload["entries"]
                ],
                written_available=True,
            )
        elif scope_changed:
            # Widening or narrowing the class/unit re-scopes the roster in place:
            # entries outside it are dropped, newly covered students are added
            # with zero marks so entered marks are never lost.
            covered = exam_scope(exam.unit, exam.batch)
            keep = set(covered.values_list("pk", flat=True))
            exam.entries.exclude(student_id__in=keep).delete()
            have = set(exam.entries.values_list("student_id", flat=True))
            missing = covered.exclude(pk__in=have)
            added = blank_entry_payloads(missing, split)
            if added:
                self._save_entries(
                    exam, added, split, multi_subject, subject_configs, replace=False
                )
        return ok(
            {**self._payload_dict(exam), "autoSms": auto_sms},
            message="Result updated",
        )

    def destroy(self, request, *args, **kwargs):
        exam = self.get_object()
        exam.delete()
        return ok(None, message="Result deleted")

    @staticmethod
    def _approve(result, approve=True):
        if approve:
            result.status = "published"
            if not result.published_at:
                result.published_at = datetime.now(timezone.utc)
        else:
            result.status = "draft"
            result.published_at = None
        result.save()
        return result

    def approve(self, request, *args, **kwargs):
        return self._set_publish(request, True)

    def unapprove(self, request, *args, **kwargs):
        return self._set_publish(request, False)

    def _set_publish(self, request, approve):
        result = self.get_object()
        result = self._approve(result, approve)
        msg = "Result approved" if approve else "Result unapproved"
        return ok(self._payload_dict(result), message=msg)


# ---------------------------------------------------------------------------
# OMR exams
# ---------------------------------------------------------------------------
class ExamFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    examName = serializers.CharField(source="exam_name")
    examDate = serializers.DateField(source="exam_date", format="%Y-%m-%d")
    subject = serializers.CharField()
    type = serializers.CharField()
    totalQuestions = serializers.IntegerField(source="total_questions")
    perMcqMarks = serializers.SerializerMethodField()
    perMcqNegativeMarks = serializers.SerializerMethodField()
    totalSets = serializers.IntegerField(source="total_sets")
    mcqTotal = serializers.SerializerMethodField()
    writtenTotal = serializers.SerializerMethodField()
    totalMarks = serializers.SerializerMethodField()
    status = serializers.CharField()
    rows = serializers.SerializerMethodField()
    subjects = serializers.SerializerMethodField()
    answerKeys = serializers.JSONField(source="answer_keys", required=False)
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.pk

    def get_perMcqMarks(self, obj):
        return decimal_to_number(obj.per_mcq_marks)

    def get_perMcqNegativeMarks(self, obj):
        return decimal_to_number(obj.per_mcq_negative_marks)

    def get_mcqTotal(self, obj):
        return decimal_to_number(obj.total_mcq_marks)

    def get_writtenTotal(self, obj):
        return decimal_to_number(obj.total_written_marks)

    def get_totalMarks(self, obj):
        return decimal_to_number(obj.total_marks)

    def get_rows(self, obj):
        # Block height lives on the template. Without it the answer key and
        # sheet preview lay a long subject out as one giant block while
        # grading (exam_dict_of) splits it — the key then saves under a block
        # shape the grader never reads.
        layout = template_layout_of(obj)
        return layout.get("rows", 0) if layout else 0

    def get_subjects(self, obj):
        # Backfilled with the template's layout (rows/multiple/option layout),
        # the same reading exam_dict_of grades from. Raw obj.subjects carries
        # no rows, which collapsed every split subject into a single block.
        return exam_subjects_of(obj)

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)

    def to_representation(self, obj):
        data = super().to_representation(obj)
        data["type"] = OMR_TYPE_MAP_REV.get(obj.type, obj.type)
        data["status"] = OMR_STATUS_MAP_REV.get(obj.status, obj.status)
        return data

    def create(self, validated_data):
        payload = self.context.get("payload") or {}
        status_raw = str(payload.get("status") or "Upcoming")
        template = None
        if payload.get("templateId"):
            template = ExamTemplate.objects.filter(pk=payload["templateId"]).first()
        exam = Exam(
            exam_name=payload.get("examName", ""),
            exam_date=payload.get("examDate"),
            status=OMR_STATUS_MAP.get(status_raw, "draft"),
            answer_keys=payload.get("answerKeys") or {},
            template=template,
            total_sets=to_number(payload.get("totalSets")) or 1,
        )
        exam.capture_paper_totals()
        exam.save()
        return exam

    def update(self, obj, validated_data):
        payload = self.context.get("payload") or {}
        if "examName" in payload:
            obj.exam_name = str(payload["examName"])
        if "totalSets" in payload:
            obj.total_sets = to_number(payload["totalSets"]) or 1
        if "answerKeys" in payload:
            obj.answer_keys = payload["answerKeys"] or {}
        if payload.get("examDate"):
            obj.exam_date = payload["examDate"]
        if payload.get("status") is not None:
            obj.status = OMR_STATUS_MAP.get(str(payload["status"]), obj.status)
        if payload.get("templateId"):
            obj.template = ExamTemplate.objects.filter(pk=payload["templateId"]).first()
            obj.capture_paper_totals()
        obj.save()
        return obj


class ExamViewSet(EnvelopeMixin, ModelViewSet):
    # The template and its subject rows are read for every exam on the way out
    # (Exam.subject and Exam.subjects are both properties off the template), so
    # without these two the list costs one query for the exams and then two more
    # per exam.
    queryset = Exam.objects.select_related("template", "unit", "batch").prefetch_related(
        "template__subjects"
    )
    serializer_class = ExamFrontSerializer
    lookup_field = "pk"

    def get_queryset(self):
        qs = self.queryset.all()
        params = self.request.query_params
        if params.get("id"):
            qs = qs.filter(pk=params["id"])
        if params.get("subject"):
            # Exam.subject is a property assembled from the template's subjects,
            # so the filter joins through the template rather than a column.
            #
            # distinct() because that join is a reverse one: a paper with
            # "English" and "General English" on it matches twice and comes back
            # as two rows of the same exam. The ordering is on the exam's own
            # date, which is what lets the database collapse those rows.
            qs = qs.filter(template__subjects__subject__icontains=params["subject"]).distinct()
        if params.get("status"):
            qs = qs.filter(status=OMR_STATUS_MAP.get(str(params["status"]), params["status"]))
        return qs.order_by("-exam_date")

    def list(self, request, *args, **kwargs):
        return ok(
            ExamFrontSerializer(self.get_queryset(), many=True).data,
            message="OMR exams retrieved",
        )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data, context={"payload": request.data})
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        return ok(
            ExamFrontSerializer(obj).data, message="OMR exam created", status=201
        )

    def update(self, request, *args, **kwargs):
        obj = self.get_object()
        serializer = self.get_serializer(
            obj, data=request.data, partial=True, context={"payload": request.data}
        )
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        return ok(ExamFrontSerializer(obj).data, message="OMR exam updated")

    def destroy(self, request, *args, **kwargs):
        obj = self.get_object()
        obj.delete()
        return ok(None, message="OMR exam deleted")


# ---------------------------------------------------------------------------
# OMR marks + answer keys + upload + report + sync
# ---------------------------------------------------------------------------
class OmrMarkFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    examId = serializers.SerializerMethodField()
    studentId = serializers.SerializerMethodField()
    roll = serializers.SerializerMethodField()
    studentName = serializers.CharField(source="student_name")
    answerName = serializers.CharField(source="answer_name", allow_blank=True)
    questionSet = serializers.CharField(source="question_set")
    answers = serializers.SerializerMethodField()
    evaluatedByOmr = serializers.BooleanField(source="evaluated_by_omr")
    correctCount = serializers.IntegerField(source="correct_count")
    wrongCount = serializers.IntegerField(source="wrong_count")
    skippedCount = serializers.IntegerField(source="skipped_count")
    marksObtained = serializers.SerializerMethodField()
    totalMarks = serializers.SerializerMethodField()
    grade = serializers.CharField()
    subjectMarks = serializers.SerializerMethodField()
    questionDetails = serializers.SerializerMethodField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    def get_id(self, obj):
        return obj.pk

    def get_examId(self, obj):
        return obj.exam_id

    def get_studentId(self, obj):
        return str(obj.student_id) if obj.student_id else None

    def get_roll(self, obj):
        return "" if obj.roll is None else str(obj.roll)

    def get_answers(self, obj):
        if not obj.answers:
            return None
        # The stored object is already the block shape, so it goes out as-is.
        return obj.answers

    def get_marksObtained(self, obj):
        return decimal_to_number(obj.marks_obtained)

    def get_totalMarks(self, obj):
        return decimal_to_number(obj.total_marks)

    def get_subjectMarks(self, obj):
        return getattr(obj, "subject_marks", {}) or {}

    def get_questionDetails(self, obj):
        return getattr(obj, "question_details", {}) or {}

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)


class OmrMarksView(EnvelopeMixin, APIView):
    def get(self, request, examId):
        marks = (
            OmrMark.objects.filter(exam_id=examId, refused_reason__isnull=True)
            .select_related("student", "exam")
        )
        return ok(OmrMarkFrontSerializer(marks, many=True).data, message="OMR marks retrieved")


class OmrMarksPostView(EnvelopeMixin, APIView):
    def post(self, request):
        payload = request.data
        # The client sends the edited subjects as a JSON string, since this view
        # is also reachable with query params, which cannot carry a list.
        edited_subjects = payload.get("editedSubjects")
        if isinstance(edited_subjects, str) and edited_subjects.strip():
            try:
                edited_subjects = json.loads(edited_subjects)
            except (TypeError, ValueError):
                edited_subjects = [edited_subjects]
        elif not isinstance(edited_subjects, list):
            edited_subjects = None
        exam = Exam.objects.filter(pk=payload.get("examId")).first()
        if not exam:
            return Response(
                {"success": False, "message": "OMR exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        student = Student.find(payload.get("studentId", ""))
        if not student:
            return Response(
                {"success": False, "message": "Student not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        exam_dict = exam_dict_of(exam)
        total_marks = to_number(payload.get("totalMarks")) or to_number(exam_dict.get("totalQuestions"))
        try:
            roll = int(payload.get("roll")) if payload.get("roll") not in (None, "") else None
        except (TypeError, ValueError):
            roll = None
        if payload.get("answers"):
            evaluated = evaluate_omr_mark_exam(exam_dict, {**payload, "editedSubjects": edited_subjects})
            defaults = {
                "marks_obtained": evaluated["marksObtained"],
                "total_marks": evaluated["totalMarks"],
                "grade": evaluated["grade"],
                "answers": evaluated["answers"],
                "answer_name": str(payload.get("answerName") or ""),
                "evaluated_by_omr": True,
                "correct_count": evaluated["correctCount"],
                "wrong_count": evaluated["wrongCount"],
                "skipped_count": evaluated["skippedCount"],
                "subject_marks": evaluated.get("subjectMarks") or {},
                "question_details": evaluated.get("questionDetails") or {},
            }
        else:
            marks_val = to_number(payload.get("marks"))
            total_marks = to_number(payload.get("totalMarks")) or total_marks
            defaults = {
                "marks_obtained": marks_val,
                "total_marks": total_marks or 0,
                "grade": grade_for(marks_val, total_marks or 1),
                "answers": {},
                "answer_name": str(payload.get("answerName") or ""),
                "evaluated_by_omr": False,
                "correct_count": 0,
                "wrong_count": 0,
                "skipped_count": 0,
                "subject_marks": {},
                "question_details": {},
            }
        question_set = str(payload.get("questionSet") or "1")
        # A hand-entered mark fills the same slot a refused scan of that student
        # and set occupies, so the entry clears the refusal and becomes the mark.
        mark, _ = OmrMark.objects.update_or_create(
            exam=exam,
            student=student,
            question_set=question_set,
            defaults={
                **defaults,
                "roll": roll,
                "student_name": payload.get("studentName") or student.name,
                "refused_reason": None,
            },
        )
        return ok(OmrMarkFrontSerializer(mark).data, message="OMR mark saved", status=200)


class OmrMarkDeleteView(EnvelopeMixin, APIView):
    def delete(self, request, pk):
        mark = OmrMark.objects.filter(pk=pk).first()
        if not mark and pk:
            mark = OmrMark.objects.filter(pk=pk).first()
        if not mark:
            return Response(
                {"success": False, "message": "OMR mark not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        mark.delete()
        return ok(None, message="OMR mark deleted")


# A reset throws away every scanned row for one exam, graded and refused alike,
# so it asks for a signed-in admin and names the module gate itself — the same
# reasoning as REFUSED_PERMISSION_CLASSES below, and for the same reason: naming
# permission_classes replaces the project default outright.
class OmrMarksResetView(EnvelopeMixin, APIView):
    """DELETE: throw away every OMR row on one exam, so it can be scanned afresh.

    This is the "start the exam over" button. A whole exam of marks is thrown
    away, refused sheets included, because a refused sheet is only worth keeping
    when the scans around it are the ones the person is still working through —
    once the exam is being rescanned from scratch those old rows are stale copies
    of the same students, and leaving them would double the refused counts and put
    two different answers for one paper in front of whoever grades it.

    The audit trail is deliberately not cleared: OmrRefusedAction points at a mark
    with SET_NULL, so the record of who fixed what outlives the row it describes.
    That is the model's own decision (see OmrRefusedAction) and a reset is not a
    reason to overrule it.

    Refuses a published exam for the same reason grading one does: its result has
    gone out, and quietly emptying the marks underneath it would leave parents
    reading a mark sheet that no longer matches the number next to it. Send it
    back to pending first — that is reversible, and this is not.
    """

    permission_classes = [IsAuthenticated, ModuleGatePermission, IsAdminOrSuperadmin]

    def delete(self, request, examId):
        exam = Exam.objects.filter(pk=examId).first()
        if not exam:
            return Response(
                {"success": False, "message": "Exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        if exam.status == Exam.Status.PUBLISHED or exam.published_at:
            return Response(
                {
                    "success": False,
                    "message": (
                        f"“{exam.exam_name}” is already published. Move it back to "
                        "pending before clearing its scanned sheets, so the marks "
                        "parents have already seen are not quietly taken away "
                        "underneath them."
                    ),
                    "errors": {},
                },
                status=http_status.HTTP_409_CONFLICT,
            )
        # Counted before the delete and split by outcome, because a reset that
        # says "done" without saying what it removed leaves the person unable to
        # tell a working button from one that quietly matched nothing.
        marks = OmrMark.objects.filter(exam=exam)
        total = marks.count()
        refused = marks.filter(refused_reason__isnull=False).count()
        graded = total - refused
        marks.delete()
        return ok(
            {"deleted": total, "graded": graded, "refused": refused},
            message=(
                f"Removed {total} OMR row{'s' if total != 1 else ''} from this exam "
                f"({graded} graded, {refused} refused)."
                if total
                else "This exam had no OMR rows to remove."
            ),
        )


# Reading a refused sheet shows a student's answered bubbles, so both views below
# ask for a signed-in admin. ModuleGatePermission is named explicitly rather than
# left to the default: naming permission_classes on a view replaces the project
# default outright, so leaving it out would quietly drop the module gate too.
REFUSED_PERMISSION_CLASSES = [IsAuthenticated, ModuleGatePermission, IsAdminOrSuperadmin]

# How near a roll has to be to be offered as who a sheet might belong to. Two
# digits covers a misread bubble without offering the whole class, which would
# leave the reader no better off than the roll they started with.
REFUSED_ROLL_NEAR_MISS = 2
REFUSED_CANDIDATE_LIMIT = 6


def _int_or_none(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def refused_roll_candidates(exam, roster, scanned_roll, limit=REFUSED_CANDIDATE_LIMIT):
    """Students in the exam's class whose roll is near the one that was scanned.

    A refused sheet is very often refused only because the roll could not be
    matched, and the scan is usually right about the number while being wrong
    about a digit or about the batch. So this walks the class once and offers the
    rolls close enough to be worth a look, nearest first, flagging the ones that
    sit in the exam's own batch separately from the ones that do not. Those are
    suggestions for a person to confirm, never an assignment: the row keeps no
    student until something deliberately sets one.
    """
    if not exam or not roster:
        return []
    number = _int_or_none(scanned_roll)
    if number is None:
        # A roll that is not a number at all cannot be near a numbered roll, and
        # guessing one would be worse than saying nothing.
        return []
    scored = []
    for entry in roster:
        roll = entry.get("roll")
        if roll is None:
            continue
        distance = abs(roll - number)
        if distance > REFUSED_ROLL_NEAR_MISS:
            continue
        in_batch = exam.batch_id is not None and entry.get("batch_id") == exam.batch_id
        # Nearest roll first, then the ones in the right batch, then by roll, so
        # the order is stable and the best guess is always at the top.
        scored.append((distance, 0 if in_batch else 1, roll, entry))
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [
        {
            # The student's own id, not the row's key: the page turns this
            # straight into a student's own page and into the id it grades by,
            # and both endpoints are addressed by that id.
            "id": str(entry.get("id")),
            "roll": str(roll),
            "name": entry.get("name") or "",
            "inBatch": in_batch,
            # Carried through so the page can say how far off the scan was
            # instead of implying an exact match.
            "distance": distance,
        }
        for distance, _, roll, entry in scored[:limit]
    ]


def _refused_roster(exam):
    """Every student in the exam's class, with what they take, read once.

    One query for the class rather than one per refused row, because a page of
    refusals would otherwise ask the same question a hundred times over. The
    subjects come along for the ride in a second query, still one for the whole
    page, because a sheet refused for a wrong subject cannot be read at all
    without them: the page marks the offending block by comparing it against the
    student's own record, and with no record there is nothing to compare to.
    """
    if not exam:
        return []
    roster = list(
        Student.objects.filter(unit_id=exam.unit_id)
        .values("id", "roll", "name", "batch_id")
        .order_by("roll")
    )
    if not roster:
        return roster
    taken = {}
    for student_id, label in (
        StudentSubject.objects.filter(student__unit_id=exam.unit_id)
        .values_list("student_id", "subject__label")
        .order_by("student_id", "subject__label")
    ):
        taken.setdefault(student_id, []).append(label)
    for entry in roster:
        entry["subjects"] = taken.get(entry["id"], [])
    return roster


def _roll_match(exam, roster, scanned_roll):
    """The student this roll belongs to, if the roll is one of the class's.

    A refused row usually has no student of its own, and that is mostly the
    point of it being refused. But not always: rows carried over from the old
    refusals table were all filed without one, and for those the roll can still
    land exactly on a student in the class. Reporting that as "not matched" when
    the roll does match is the one answer the page must never get wrong, because
    it sends whoever is reading it looking for a student who is sitting right
    there under that number.

    This resolves the name for display only. The row keeps no student, because
    attaching one is a decision someone has to make on purpose, not something a
    read of the page should do behind their back.
    """
    if not exam or not roster:
        return None
    number = _int_or_none(scanned_roll)
    if number is None:
        return None
    for entry in roster:
        if entry.get("roll") != number:
            continue
        if exam.batch_id is not None and entry.get("batch_id") != exam.batch_id:
            # A real roll in the class but not in this exam's batch is a near
            # miss, not a match: filing the sheet here would misattribute it.
            continue
        return {
            # The student's own id, so that the page can link to this student's
            # own page and grade under them without a second lookup.
            "id": str(entry.get("id")),
            "roll": str(entry["roll"]),
            "name": entry.get("name") or "",
            # What this student takes, so a sheet refused for a block on a subject
            # they do not take can still be read: without it the page has no way
            # to say which of the four blocks is the offending one.
            "subjects": list(entry.get("subjects") or []),
        }
    return None


class OmrRefusedRowSerializer(serializers.Serializer):
    """One refused scan, in the shape the refused page reads.

    A refused sheet is only worth looking at if the person looking can tell two
    things off it: what the scanner read, and who it was trying to read. So the
    student is sent alongside the raw roll even though a refused row usually has
    no student at all, and the roster near that roll is sent with it, because
    "no student has roll 0007" is not something a person can act on and
    "0007 is probably 7, which is Rahim, in the other batch" is.
    """

    id = serializers.IntegerField(source="pk")
    reason = serializers.IntegerField(source="refused_reason")
    reasonText = serializers.SerializerMethodField()
    scannedExamId = serializers.IntegerField(source="scanned_exam_id", allow_null=True)
    scannedRoll = serializers.CharField(source="scanned_roll", allow_blank=True)
    roll = serializers.SerializerMethodField()
    questionSet = serializers.CharField(source="question_set")
    # The student's public id rather than the relation's own key. Every other
    # student endpoint in the frontend is addressed by public id, so a number
    # here is an id the rest of the app cannot use: the page's own links to the
    # student, and the students endpoint it searches by class, would find
    # nothing.
    studentId = serializers.SerializerMethodField()
    studentName = serializers.CharField(source="student_name")
    studentRoll = serializers.SerializerMethodField()
    # What the student actually takes. A block naming a subject outside this list
    # is the one thing that makes a sheet get refused for a wrong subject, so the
    # page can point at it instead of leaving the reader to know the roster.
    studentSubjects = serializers.SerializerMethodField()
    # Who the roll might have been. Read-only suggestions, never an assignment.
    candidates = serializers.SerializerMethodField()
    # The student this roll is, when the row itself has none. Display only, for
    # rows carried over without a student, where the roll still lands exactly.
    rollMatch = serializers.SerializerMethodField()
    answerName = serializers.CharField(source="answer_name", allow_blank=True)
    createdAt = serializers.SerializerMethodField()
    blocks = serializers.SerializerMethodField()

    def get_reasonText(self, obj):
        return obj.get_refused_reason_display() if obj.refused_reason else ""

    def get_roll(self, obj):
        return "" if obj.roll is None else str(obj.roll)

    def get_studentId(self, obj):
        student = getattr(obj, "student", None)
        return str(student.pk) if student is not None else None

    def get_studentRoll(self, obj):
        student = getattr(obj, "student", None)
        return "" if student is None or student.roll is None else str(student.roll)

    def get_studentSubjects(self, obj):
        student = getattr(obj, "student", None)
        if student is None:
            return []
        labels = getattr(student, "refused_subject_labels", None)
        if labels is not None:
            return [str(subject.label) for subject in labels]
        return [str(name) for name in taken_subjects(student).values_list("label", flat=True)]

    def get_candidates(self, obj):
        # A roll that lands exactly on a student has no business offering a
        # shortlist as well: the name is the answer, and five rolls around it
        # would only bury it.
        if _roll_match(self.context.get("exam"), self.context.get("roster"), obj.scanned_roll):
            return []
        return refused_roll_candidates(
            self.context.get("exam"),
            self.context.get("roster"),
            obj.scanned_roll,
        )

    def get_rollMatch(self, obj):
        if getattr(obj, "student", None) is not None:
            return None
        return _roll_match(self.context.get("exam"), self.context.get("roster"), obj.scanned_roll)

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_blocks(self, obj):
        """The filled sheet, one entry per printed block.

        A refused sheet is never graded, so its bubbles are the only evidence of
        what the scanner read. Flattening each block's cells to a readable string
        is what lets someone see a misread roll on the page instead of having to
        open the stored JSON. A block nobody filled is left as an empty string
        rather than dropped, so a blank subject still shows as a blank subject.

        The stored key goes out with it, because a block can only be moved once
        the page can name which one. The subject label is what a person reads and
        the key is what the server grades, and settling a sheet means saying
        "these answers" and "that block" about the same pair of things.
        """
        container = (obj.answers or {}).get("answer_block")
        if not isinstance(container, dict):
            return []
        blocks = []
        for key in sorted(container):
            if not key.startswith("block_") or not isinstance(container[key], dict):
                continue
            cells = container[key].get("answer")
            cells = cells if isinstance(cells, list) else []
            blocks.append(
                {
                    "key": key,
                    "subject": str(container[key].get("subject") or ""),
                    "answers": "-".join(str(cell or "") for cell in cells),
                    "answered": sum(1 for cell in cells if str(cell or "").strip()),
                    "skipped": sum(1 for cell in cells if not str(cell or "").strip()),
                }
            )
        return blocks


class OmrRefusedListView(EnvelopeMixin, APIView):
    """GET: every refused scan on one exam, grouped by why it was refused.

    The sheet is filed under its exam when the exam could be found, and under
    the exam number the scanner sent when it could not, so a row that says
    "exam not found" still belongs to the exam it was scanned for. Both are
    collected here, because that row is the one most worth reading.

    All five reasons are always returned, including the ones with nothing
    against them, so the wording lives with the row it describes and the page
    never has to carry a copy of the reasons itself.
    """

    permission_classes = REFUSED_PERMISSION_CLASSES

    def get(self, request, examId):
        exam = Exam.objects.filter(pk=examId).select_related("unit", "batch").first()
        if not exam:
            return Response(
                {"success": False, "message": "Exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        rows = list(
            OmrMark.objects.filter(
                Q(exam_id=exam.pk) | Q(exam_id__isnull=True, scanned_exam_id=exam.pk),
                refused_reason__isnull=False,
            )
            .select_related("student")
            .prefetch_related(
                Prefetch(
                    "student__subjects",
                    # Only the label is ever shown, so the subject rows are cut
                    # down to it rather than dragging every field of every subject
                    # of every student through a page of refusals. A nested
                    # prefetch cannot take a values_list, so the labels are read
                    # off the objects here instead.
                    #
                    # Narrowed to the real subjects for the same reason the row
                    # itself is: this is the list a block is compared against, and
                    # an admission fee in it puts a subject on the page that the
                    # student is not taught.
                    queryset=Subject.objects.only("label").filter(
                        status=Subject.FeeType.SUBJECT
                    ),
                    to_attr="refused_subject_labels",
                )
            )
            .order_by("refused_reason", "scanned_roll", "created_at", "pk")
        )
        # The class is read once and shared by every row, and a row's student is
        # read with it, so the page costs a fixed three queries however many
        # sheets were refused.
        roster = _refused_roster(exam)
        context = {"exam": exam, "roster": roster}
        groups = {reason: [] for reason, _ in OmrMark.Reason.choices}
        for row in rows:
            groups.setdefault(row.refused_reason, []).append(
                OmrRefusedRowSerializer(row, context=context).data
            )
        reasons = [
            {
                "reason": reason,
                "label": label,
                "count": len(groups.get(reason, [])),
                "rows": groups.get(reason, []),
            }
            for reason, label in OmrMark.Reason.choices
        ]
        return ok(
            {
                "examId": exam.pk,
                "examName": exam.exam_name,
                "examDate": as_date_iso(exam.exam_date),
                # The class and batch the sheets belong to, as public ids, so a
                # person fixing one can search this exam's own students for the
                # right one without first working out where they went. Public ids
                # rather than the relation's own keys, because the students
                # endpoint is filtered by public id and a numeric key there
                # matches nothing at all.
                "unitId": exam.unit.public_id if exam.unit_id else None,
                "batchId": exam.batch.public_id if exam.batch_id else None,
                "total": sum(group["count"] for group in reasons),
                "reasons": reasons,
            },
            message="Refused OMR sheets retrieved",
        )


class OmrRefusedSubjectsPreviewView(EnvelopeMixin, APIView):
    """POST: what settling this sheet would do to the student's subjects.

    Read-only, and asked for as soon as a student is chosen rather than at
    grading time, because the two possible answers are settled in opposite ways
    and the page has to offer the right one before anything is pressed: a
    subject this class teaches is put on the student on the student's own page,
    and a subject this class does not teach is emptied off the sheet. Offering
    the first as a button the person has to mean, and the second as a button
    that says what it will do, is the whole difference between the two.

    Deciding it here rather than in the browser is the point. "Does this class
    teach English" is answered by a relation and a label together, and the
    browser is given only the names on the sheet, so it could not answer it
    without copying that answer, which is how two versions of it end up.
    """

    permission_classes = REFUSED_PERMISSION_CLASSES

    def post(self, request, rowId):
        row = OmrMark.objects.filter(pk=rowId).first()
        if not row:
            return Response(
                {"success": False, "message": "Refused sheet not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        if not row.refused_reason:
            return Response(
                {
                    "success": False,
                    "message": "This sheet is already graded",
                    "errors": {},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        exam = _refused_exam_of(row)
        if not exam:
            return Response(
                {
                    "success": False,
                    "message": (
                        "This sheet names an exam that no longer exists, so there "
                        "is nothing to compare its subjects against."
                    ),
                    "errors": {},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        student = _refused_student_of(request, exam, row)
        if not student:
            return Response(
                {
                    "success": False,
                    "message": "Choose which student this sheet belongs to first",
                    "errors": {"studentId": "required"},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        sheet = row.answers if isinstance(row.answers, dict) else {}
        addable, dropped = _class_split_off_subjects(
            exam, _offending_subjects(sheet, student)
        )
        # The set being graded, not the row's own. Which blocks a set of answers
        # can be moved into depends on which of them hold an answer key for that
        # set, so a pair offered against the row's set is not necessarily a pair
        # the grading will accept — and the person changing the set is the one who
        # knows which paper is in front of them, so their set is the one asked
        # about. Falling back to the row's own keeps an older caller working.
        asked_set = normalise_set(request.data.get("set")) or normalise_set(row.question_set)
        sources, targets = _transferable_blocks(exam, sheet, student, asked_set)
        return ok(
            {
                # The student's id, as everywhere else a student is named to the
                # frontend: this is what the page carries into the grading
                # request and into the student's own page.
                "studentId": str(student.pk),
                "studentName": student.name,
                # Said back, so a page that asked about one set can tell the answer
                # belongs to the set it is still showing.
                "set": asked_set,
                "addable": addable,
                "dropped": dropped,
                "transferSources": sources,
                "transferTargets": targets,
            },
            message="Subject split for this sheet retrieved",
        )


class OmrRefusedSheetView(EnvelopeMixin, APIView):
    """GET: one refused sheet, as the paper it was scanned from.

    The refused list flattens each block's bubbles into a readable string, which
    is what a row in a list wants and what a person cannot correct: a tick that
    was read on the wrong question cannot be unticked from "2-4-3-1". So the paper
    is read here in the shape it was printed, one cell per question, in the order
    the blocks were printed, and the page lays it out block by block with the
    question numbers each one occupies.

    The bubbles are still the scanner's. Reading the sheet and changing it are
    two different things, and only the second one is a decision somebody makes
    with the paper in their hands, so this only reads.

    Every block is sent with the questions it has, whether or not the scan filled
    any of them in. A block left blank is the one worth seeing closely, since a
    block the student did take sitting empty is how a misplaced answer gets
    noticed in the first place.
    """

    permission_classes = REFUSED_PERMISSION_CLASSES

    def get(self, request, rowId):
        row = OmrMark.objects.filter(pk=rowId).first()
        if not row:
            return Response(
                {"success": False, "message": "Refused sheet not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        exam = _refused_exam_of(row)
        if not exam:
            return Response(
                {
                    "success": False,
                    "message": (
                        "This sheet names an exam that no longer exists, so there "
                        "is no paper to lay it out on."
                    ),
                    "errors": {},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        exam_dict = exam_dict_of(exam)
        stored = (row.answers or {}).get("answer_block")
        stored = stored if isinstance(stored, dict) else {}
        blocks = []
        for block in omr_blocks(exam_dict):
            cells = (stored.get(block["key"]) or {}).get("answer")
            cells = cells if isinstance(cells, list) else []
            # Padded to the block's real length, so a block the scan read short
            # still comes back with a cell for every question on the paper. A row
            # that is short by one is shorter here than the page would draw, and
            # the tick that lands past the end would have nowhere to go.
            answers = [str(cell or "") for cell in cells[: block["count"]]]
            answers += [""] * (block["count"] - len(answers))
            blocks.append(
                {
                    "key": block["key"],
                    "subject": block["subject"],
                    "start": block["start"],
                    "end": block["end"],
                    "count": block["count"],
                    "optionsPerRow": block.get("optionsPerRow"),
                    "optionLabels": block.get("optionLabels") or [],
                    "multiple": bool(block.get("multiple")),
                    "answers": answers,
                    "answered": sum(1 for cell in answers if cell.strip()),
                }
            )
        return ok(
            {
                "rowId": row.pk,
                "examId": exam.pk,
                "set": normalise_set(row.question_set) or "",
                # What the scanner wrote, kept as it was written. `set` above reads
                # as nothing for a set this exam does not have, and the page cannot
                # say a sheet was refused for naming a set it has never heard of
                # without being told what that set was called.
                "scannedSet": str(row.question_set or ""),
                # Every set this exam has, so the set can be chosen here rather than
                # sent back to the list to be settled there. Sent rather than worked
                # out in the browser because which sets exist, and which of them has
                # an answer key, are both facts about the exam — and a page guessing
                # them would offer a set that scores every answer zero without saying
                # so.
                "sets": _refused_sets(exam, row.question_set),
                "answerName": row.answer_name,
                "blocks": blocks,
            }
        )


class OmrRefusedGradeView(EnvelopeMixin, APIView):
    """POST: put a refused sheet right and grade it.

    Every refusal is a fact about the sheet that the scan could not settle on
    its own: the set bubble was empty, the roll matched nobody, or a block
    answered a subject the student does not take. The sheet itself is kept
    whole, so all of these can be settled afterwards without rescanning the
    paper.

    What this cannot do is guess. The scan that produced the refusal has already
    said it does not know the answer, so the caller supplies the answers, and
    every one of them is checked before anything is written:

    - The exam must exist and have an answer key for the set being graded, or
      there is nothing to grade against and every mark would be zero.
    - A published exam is refused outright. Its result has already gone out, and
      a silent change to a published number is the one mistake here that a
      student would never be told about.
    - A mark already sitting in the target slot is never graded over. This page
      exists to settle scans the scanner could not read, not to second-guess a
      result, and a mark that is already there is somebody's published number.
      The sheet is left refused and the person is sent to the result sheet, which
      can show both and ask the question this page cannot.
    - A block answering a subject the student does not take is refused, and the
      offending subjects are named. If this class teaches the subject, grading
      stops and asks for it to be added on the student's own page first, because
      a subject that reached a student by grading a paper would be a subject
      nobody chose. That subject can also be named to be left out of this one
      mark, which empties the block like the next case and leaves the record
      alone, for when the record is right and the paper is not. If the class does
      not teach it, the block is emptied off the sheet and the sheet is graded
      without it.

    The whole thing runs in one transaction and writes an ``OmrRefusedAction``,
    so a sheet that fails halfway is left refused as it was and the attempt is
    still on record.
    """

    permission_classes = REFUSED_PERMISSION_CLASSES

    def post(self, request, rowId):
        row = OmrMark.objects.filter(pk=rowId).first()
        if not row:
            return Response(
                {"success": False, "message": "Refused sheet not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        if not row.refused_reason:
            # Grading a mark that is already a mark is not a correction, it is a
            # second opinion on live marks, and it belongs on the result sheet.
            return Response(
                {
                    "success": False,
                    "message": "This sheet is already graded",
                    "errors": {},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        # Held before the rewrite, because the row is corrected in place and
        # reading it afterwards would record the new state as the old one.
        reason_before = row.refused_reason
        exam = _refused_exam_of(row)
        if not exam:
            return Response(
                {
                    "success": False,
                    "message": (
                        "This sheet names an exam that no longer exists, so it "
                        "cannot be graded here. Send it again against a real exam."
                    ),
                    "errors": {},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        set_name = normalise_set(request.data.get("set") or row.question_set)
        if not set_name:
            return Response(
                {
                    "success": False,
                    "message": "Choose which set this paper is",
                    "errors": {"set": "required"},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        if not (exam.answer_keys or {}).get(set_name):
            return Response(
                {
                    "success": False,
                    "message": (
                        f"Set {set_name} still has no answer key. Fill the key in "
                        f"first, otherwise every answer on this sheet scores zero."
                    ),
                    "errors": {"set": "no answer key"},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        if exam.status == Exam.Status.PUBLISHED or exam.published_at:
            return Response(
                {
                    "success": False,
                    "message": (
                        f"“{exam.exam_name}” is already published. Move it back to "
                        f"pending before changing a mark, so the result people have "
                        f"already seen is not quietly altered underneath them."
                    ),
                    "errors": {},
                },
                status=http_status.HTTP_409_CONFLICT,
            )

        student = _refused_student_of(request, exam, row)
        if not student:
            return Response(
                {
                    "success": False,
                    "message": (
                        "Choose which student this sheet belongs to. The roll was "
                        "not enough on its own, which is why the scan refused it."
                    ),
                    "errors": {"studentId": "required"},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        stored_sheet = row.answers if isinstance(row.answers, dict) else {}
        # Sometimes the scan is wrong about a bubble rather than about a subject,
        # and the person looking at the paper fixes it on the sheet itself. Those
        # corrected bubbles are read into the stored sheet, so the page can only
        # change what is written on the paper, never which paper it is.
        sheet, edit_problem = _hand_edited_sheet(exam, stored_sheet, request.data.get("editedSheet"))
        if edit_problem:
            return Response(
                {
                    "success": False,
                    "message": edit_problem["message"],
                    "errors": edit_problem["errors"],
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        # A sheet sent back exactly as it was scanned is a sheet that was looked
        # at, not one that was corrected. Saying otherwise would attach a
        # correction to a mark that nobody made — and the page already sends
        # nothing at all in this case, so this is the belt to that braces: a
        # caller that sends the paper back unchanged is not believed over the
        # paper itself.
        answers_edited = sheet != stored_sheet
        # A block for a subject this student does not take is not a question for
        # the person fixing the sheet. The class decides it, and the answers are
        # settled in opposite ways.
        #
        # What the class offers, the student really does take and the record was
        # simply left short. But adding a subject edits that student's record for
        # every other exam, not just this mark, so it is not done as a side effect
        # of grading a paper: the person is sent to the student's own page to
        # decide it, and this refuses until they have. A subject that appears
        # because grading happened would be a subject nobody chose.
        addable, dropped = _class_split_off_subjects(
            exam, _offending_subjects(sheet, student)
        )
        # A block answered for a subject the student does not take, sitting beside
        # one of the student's own subjects left blank, is not always a paper that
        # is simply wrong about a subject. It is also what it looks like when the
        # student wrote one subject in another subject's block. The scanner cannot
        # tell those apart from the bubbles, so the person says which block the
        # answers belong to, and they are moved there before anything is graded.
        transfers, transfer_problem = _resolve_transfers(
            exam, sheet, student, set_name, request.data.get("transfers")
        )
        if transfer_problem:
            return Response(
                {
                    "success": False,
                    "message": transfer_problem["message"],
                    "errors": transfer_problem["errors"],
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        transferred_from = [item["fromSubject"] for item in transfers]
        # A subject the class teaches can still be left out of this one mark, when
        # the record is right and the paper is not. It has to be asked for by name,
        # and the names are checked against the ones this class actually offers, so
        # that asking can only ever move a subject out of a mark, never blank off
        # something the student is recorded as taking.
        #
        # A block whose answers have been moved is asked for by that movement. It
        # has nothing left on it, and the student does not take it, so it cannot
        # stay on the mark; leaving it out is the only thing the move leaves open,
        # and the record is left alone either way.
        left_out = [
            name
            for name in _left_out_subjects(
                [*_left_out_subjects(request.data.get("leftOutSubjects")), *transferred_from]
            )
            if any(name.casefold() == offered.casefold() for offered in addable)
        ]
        # Whatever is left of the offered list is what the record is still short of.
        missing = [name for name in addable if name not in left_out]
        if missing:
            return Response(
                {
                    "success": False,
                    "message": (
                        f"Add {', '.join(missing)} to {student.name} before grading "
                        f"this sheet. This class teaches "
                        f"{'it' if len(missing) == 1 else 'them'}, so the sheet is "
                        "right and the record is short. Or name "
                        f"{'it' if len(missing) == 1 else 'them'} to be left out of "
                        "this mark, which does not change the student's record."
                    ),
                    "errors": {"missingSubjects": missing},
                },
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        # What the class does not offer is not this student's subject at all, so
        # the answers are emptied off the sheet and it is marked on what is left.
        # The block keeps its subject name: a mark smaller than the paper is only
        # explainable if the paper still shows what was written on it.
        remarks = []
        if answers_edited:
            remarks.append(
                "the scanned bubbles were corrected by hand on the sheet before "
                "grading"
            )
        if dropped:
            remarks.append(
                f"left out: {', '.join(dropped)} — filled in, but this class does "
                f"not offer {'it' if len(dropped) == 1 else 'them'}"
            )
        for item in transfers:
            remarks.append(
                f"moved the {item['fromSubject']} answers into "
                f"{item['toSubject']} — the block they were written in is not a "
                f"subject {student.name} takes, and {item['toSubject']} was left "
                "blank"
            )
        if left_out:
            remarks.append(
                f"left out of this mark only: {', '.join(left_out)} — this class "
                f"teaches {'it' if len(left_out) == 1 else 'them'}, but "
                f"{student.name} is not recorded as taking "
                f"{'it' if len(left_out) == 1 else 'them'}, and the record was not "
                "changed"
            )
        # Moved before the blocks are emptied off, because the move is what empties
        # them: taking the answers out first would leave the block they were meant
        # for blank, which is the state the sheet is already in.
        if transfers:
            sheet = _move_block_answers(sheet, transfers)
        blanked = [*dropped, *left_out]
        if blanked:
            sheet = _blank_blocks_for_subjects(sheet, blanked)
        # The record of what was decided, and the only thing that explains a mark
        # smaller than the paper once the row has left the refused list. Built
        # from the decisions themselves rather than typed in: the page has nothing
        # to show a written note in afterwards, so asking for one would collect
        # words nobody ever reads. Cut to the field's length here, where a long
        # list of subjects could otherwise run past it.
        note = " | ".join(remarks)[:255]

        # A mark already in the slot is a real mark and this is a guess, so this
        # page never grades over one. It used to offer to, behind a second press,
        # and that was the wrong place for it: the person is here because a scan
        # could not be read, not because they decided a student's result is wrong,
        # and the only number this page can offer in exchange is a mark it has not
        # checked with anybody.
        #
        # So the sheet is left refused and said where to go instead. Editing a mark
        # that is already published is the result sheet's job, and it can show the
        # old mark and this sheet side by side, which is the only way to tell
        # whether this sheet is the correction or a second attempt at a paper that
        # was already marked.
        clashing = OmrMark.objects.filter(
            exam=exam, student=student, question_set=set_name
        ).exclude(pk=row.pk).first()
        if clashing:
            return Response(
                {
                    "success": False,
                    "message": (
                        f"{student.name} already has a graded mark for set {set_name}, "
                        f"and this page will not grade over it. If this sheet is the "
                        f"correction, replace the mark from the result sheet for this "
                        f"exam instead."
                    ),
                    "errors": {"existingMark": "required"},
                },
                status=http_status.HTTP_409_CONFLICT,
            )

        with transaction.atomic():
            # Locked so two people fixing two sheets for the same student cannot
            # both read the slot as free and both write into it.
            OmrMark.objects.select_for_update().filter(
                exam=exam, student=student, question_set=set_name
            )
            mark = _grade_refused_row(exam, student, row, sheet, set_name, blanked)
            OmrRefusedAction.objects.create(
                refused=mark,
                exam=exam,
                student=student,
                scanned_roll=row.scanned_roll,
                answer_name=row.answer_name,
                question_set=set_name,
                # Read off the mark after the rewrite, so the reason that was
                # cleared is the one on record rather than whatever it became.
                reason_before=reason_before,
                reason_after=mark.refused_reason,
                # Always empty now: a subject reaches a student through that
                # student's own page, never through grading someone else's paper.
                subjects_added=[],
                subjects_dropped=blanked,
                previous_marks={},
                note=note,
                actor=request.user if request.user.is_authenticated else None,
            )
        return ok(
            {
                "rowId": row.pk,
                "markId": mark.pk,
                "studentId": str(student.pk),
                "studentName": student.name,
                "set": set_name,
                "refused": bool(mark.refused_reason),
                "reasonAfter": mark.refused_reason,
                "subjectsDropped": blanked,
                "subjectsLeftOut": left_out,
                "answersEdited": answers_edited,
                "transfersApplied": [
                    {"from": item["fromSubject"], "to": item["toSubject"]}
                    for item in transfers
                ],
                "marksObtained": str(mark.marks_obtained),
                "grade": mark.grade,
            },
            message=_grade_outcome_message(student, dropped, left_out, mark, transfers),
        )


def _refused_sets(exam, scanned=""):
    """The sets this exam has, each with whether its answer key is filled in.

    Read off the exam's own set count rather than off the keys alone, because a set
    with no key is the case a person most needs to see offered: it was printed on
    the paper, so a sheet naming it is a real sheet, and grading it against a blank
    key would score every answer on it zero. A key the exam holds beyond its set
    count is kept as well, since a key somebody filled in is a set that exists as
    far as grading is concerned.

    The set the scanner read joins the list when it is not already on it, so a sheet
    that came back naming something else can still be shown as itself rather than
    silently swapped for the nearest set that does exist.
    """
    keys = exam.answer_keys if isinstance(exam.answer_keys, dict) else {}
    names = [str(number) for number in range(1, max(1, int(exam.total_sets or 1)) + 1)]
    for name in keys:
        if str(name) not in names:
            names.append(str(name))
    named = normalise_set(scanned)
    if named and named not in names:
        names.append(named)
    return [{"name": name, "hasKey": bool(keys.get(name))} for name in names]


def _refused_exam_of(row):
    """The exam a refused sheet belongs to, whichever way it was filed."""
    if row.exam_id:
        return row.exam
    if row.scanned_exam_id:
        return Exam.objects.filter(pk=row.scanned_exam_id).first()
    return None


def _refused_student_of(request, exam, row):
    """The student a corrected sheet is being filed under.

    An explicit choice wins. Failing that the row's own student is used, and
    failing that the roll, because that is the answer the scan could not settle
    on and a person has now settled it.
    """
    chosen = str(request.data.get("studentId") or "").strip()
    if chosen:
        # The id the page sends, restricted to this class: a sheet graded for a
        # student outside the exam's class would file marks against the wrong
        # roster. Anything that is not a number names nobody, and looking a
        # foreign key up with a non-number raises rather than missing.
        return Student.find(chosen, unit_id=exam.unit_id)
    if row.student_id:
        return row.student
    return _roll_match_student(exam, row.scanned_roll)


def _roll_match_student(exam, scanned_roll):
    number = _int_or_none(scanned_roll)
    if number is None:
        return None
    students = Student.objects.filter(unit_id=exam.unit_id, roll=number)
    if exam.batch_id is not None:
        students = students.filter(batch_id=exam.batch_id)
    return students.first()


def _offending_subjects(sheet, student):
    """The filled blocks naming a subject this student does not take."""
    taken = _taken_subject_labels(student)
    if not taken:
        return []
    container = sheet.get("answer_block")
    if not isinstance(container, dict):
        return []
    missing = []
    for block in container.values():
        if not isinstance(block, dict):
            continue
        subject = str(block.get("subject") or "").strip()
        if not subject or subject.lower() in taken:
            continue
        cells = block.get("answer")
        if isinstance(cells, list) and any(str(cell or "").strip() for cell in cells):
            if subject not in missing:
                missing.append(subject)
    return missing


def _class_split_off_subjects(exam, names):
    """Sort subject names into the ones this class offers and the ones it does not.

    A name is "offered" when a subject of that label exists and belongs to the
    exam's own class, by relation or by the label it was filed under. Both are
    checked because the class link and the name were written by different code
    paths over the years, and a subject that this class really does teach should
    not be left off a student's record because one of the two is missing.

    Deliberately not "any subject of that name": the same label can sit under a
    different class, and a student in Class 10 is not taught whatever a Class 9
    happened to call General Knowledge.
    """
    offered = []
    dropped = []
    for name in names:
        subject = _class_subject_named(exam, name)
        if subject is None:
            dropped.append(name)
        else:
            offered.append(subject.label)
    return offered, dropped


def _class_subject_named(exam, name):
    """The subject of that label this exam's class teaches, if there is one."""
    unit = exam.unit
    candidates = Subject.objects.filter(label__iexact=name)
    if not candidates.exists():
        return None
    label = unit.label if unit else ""
    for subject in candidates:
        if unit and subject.unit_id == unit.pk:
            return subject
        if unit and subject.unit_name == label:
            return subject
    return None


def _left_out_subjects(raw):
    """The subject names the caller asked to keep out of this mark.

    Read as names rather than as yes or no on the whole sheet, so a sheet with
    two offending blocks can have one left out and the other waited on, and so
    the caller cannot blank off anything it has not named. Anything that is not
    a list of names is treated as no names asked for, which is the answer that
    leaves the sheet refused rather than quietly marking it smaller.
    """
    if not isinstance(raw, list):
        return []
    names = []
    for item in raw:
        name = str(item or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def taken_subjects(student):
    """The subjects this student is recorded as taking, as rows.

    Narrowed to the rows that are actually subjects. `Subject` is the fee table,
    so an admission fee sits in it beside the subjects a student is taught, held
    by the same relation: a "Course" admission fee of 20000 linked to a student
    made them look like they took a subject called Course. That is not a near
    miss either — the scanner and the refused pages both read a block by the
    name printed on it, so a fee row in this list is a name that can be matched
    against a paper and a label shown to whoever is correcting one.

    Only the rows filed as subjects are subjects. The fee rows are left alone:
    they are what the student was charged, and a filter here is not a place to
    change that.
    """
    return student.subjects.filter(status=Subject.FeeType.SUBJECT)


def _taken_subject_labels(student):
    """What this student is recorded as taking, folded to compare on."""
    return {
        str(name).strip().lower() for name in taken_subjects(student).values_list("label", flat=True)
    }


def _block_key_for(exam, set_name, subject):
    """The answer key this subject has of its own for this set, if it has one.

    The one thing a moved block cannot do without. The answers are graded against
    the key belonging to the block they were moved into, so a block with no key
    would take the answers and score every one of them zero, and nothing on the
    sheet would say so. A refused sheet is a second look at a paper, and a paper
    that scores zero because a key is missing is the one answer here that would
    be right by accident.

    The key is also where a block's real number of questions comes from, since a
    block the student left blank has no bubbles on it to count.
    """
    if not subject:
        return None
    wanted = subject.strip().lower()
    container = (exam.answer_keys or {}).get(set_name)
    if not isinstance(container, dict):
        return None
    for key in container.values():
        if not isinstance(key, dict):
            continue
        if str(key.get("subject") or "").strip().lower() == wanted:
            return key
    return None


def _printed_option_labels(exam, key):
    """The option labels the paper printed on one block, or nothing.

    Read from the exam's own layout, which is the snapshot it took when it was
    created, so it describes the paper that came off the printer rather than the
    template as it stands today. The same labels are what the sheet endpoint sends
    to the page, so this is what the person was looking at when they ticked.
    """
    if exam is None:
        return []
    try:
        blocks = omr_blocks(exam_dict_of(exam))
    except TypeError:
        return []
    for block in blocks:
        if block.get("key") != key:
            continue
        labels = block.get("optionLabels")
        if not isinstance(labels, list):
            return []
        return [str(label).strip() for label in labels if str(label or "").strip()]
    return []


def _sheet_option_values(original_cells, printed):
    """The option letters a block's bubbles can carry.

    Read off the paper, not off the scan. The exam's layout is the snapshot the
    paper was printed from, so it is the one description of which bubbles exist
    that does not depend on the scanner having read them; the scan is a single
    sample of what was seen, and is silent about everything it missed. Reading
    the letters off that sample would make the two commonest corrections on a
    refused sheet impossible: filling in a block the scan came back empty on, and
    moving a tick off the bubble it misread onto one it did not read at all. Both
    are the whole reason this page exists.

    A paper that carries no labels of its own falls back to what was read, because
    then the scan is the only description of the bubbles there is.
    """
    values = {str(label).strip() for label in printed or [] if str(label or "").strip()}
    if values:
        return sorted(values)
    for cell in original_cells:
        for part in str(cell or "").replace(",", "-").split("-"):
            part = part.strip()
            if part:
                values.add(part)
    return sorted(values)


def _stored_allows_multiple(stored_container, block):
    """Whether the scanned paper has room for two bubbles on one question.

    The flag is written beside the blocks, as ``answer_block["multiple_answer"]``,
    because it belongs to the whole paper: every subject on it was printed the same
    way. Older sheets and hand-built ones have been seen carrying it on the block
    itself, so both are read — the block first, since that is the narrower claim,
    and then the container, which is the one the layout code writes.

    ``yes``/``no`` is how the label is stored, so a missing or unrecognised value
    answers no: a paper that cannot say it takes two bubbles is a paper where a
    second bubble is a double fill, and refusing it is the safe reading.
    """
    for source, key in ((block, "multiple_answer"), (stored_container, "multiple_answer")):
        if not isinstance(source, dict):
            continue
        raw = source.get(key)
        if isinstance(raw, bool):
            return raw
        if raw is None:
            continue
        return str(raw).strip().lower() in {"yes", "true", "1"}
    return False


def _hand_edited_sheet(exam, stored, raw):
    """The sheet with a person's corrections read into it, and what was wrong.

    A refused sheet is a paper somebody is looking at, and sometimes the scan is
    wrong about a single bubble rather than about a whole subject: a tick that was
    read on the wrong question, an option letter that came out blank. Those are
    fixed by hand on the sheet itself, so the corrected bubbles come in here and
    the row is graded from them.

    The corrections are read *into* the stored sheet rather than replacing it, so
    they can only ever change what is written on the paper. Everything the page
    cannot legitimately decide is refused:

    - A block that is not on the stored sheet, or one that is missing, changes
      which questions are being answered, which is not a correction.
    - A block with a different number of bubbles from the stored one would shift
      every answer after it, so the count has to match.
    - A cell holding something that is not an option letter, or more than one on a
      single-answer question, is not a bubble anybody could have filled in.
    """
    if raw in (None, "", [], {}):
        return stored, None
    if not isinstance(raw, dict):
        return None, {
            "message": "The corrected sheet could not be read.",
            "errors": {"sheet": "expected an object"},
        }
    container = raw.get("answer_block")
    if not isinstance(container, dict):
        return None, {
            "message": "The corrected sheet has no answer block to read.",
            "errors": {"sheet": "no answer block"},
        }
    stored_container = stored.get("answer_block") if isinstance(stored, dict) else None
    if not isinstance(stored_container, dict):
        return None, {
            "message": "This sheet has no stored answer block to correct.",
            "errors": {"sheet": "nothing to correct"},
        }

    stored_keys = {key for key in stored_container if key.startswith("block_")}
    sent_keys = {key for key in container if key.startswith("block_")}
    unknown = sorted(sent_keys - stored_keys)
    if unknown:
        return None, {
            "message": (
                f"This sheet has no block {', '.join(unknown)}. A corrected "
                "sheet can only change the answers on the sheet that was "
                "scanned, not add a block to it."
            ),
            "errors": {"sheet": "unknown block"},
        }
    missing = sorted(stored_keys - sent_keys)
    if missing:
        return None, {
            "message": (
                f"The corrected sheet is missing {', '.join(missing)}. Every block "
                "on the scanned paper has to be sent back, or the answers left off "
                "it would be silently kept instead of being a correction."
            ),
            "errors": {"sheet": "missing block"},
        }

    sheet = copy.deepcopy(stored)
    for key in sorted(sent_keys):
        block = container[key]
        original = stored_container[key]
        if not isinstance(block, dict) or not isinstance(original, dict):
            return None, {
                "message": f"Block {key} could not be read.",
                "errors": {"sheet": f"unreadable {key}"},
            }
        cells = block.get("answer")
        if not isinstance(cells, list):
            return None, {
                "message": f"Block {key} was sent without a list of answers.",
                "errors": {"sheet": f"unreadable {key}"},
            }
        original_cells = original.get("answer")
        original_cells = original_cells if isinstance(original_cells, list) else []
        if len(cells) != len(original_cells):
            return None, {
                "message": (
                    f"Block {key} was sent with {len(cells)} answers but the "
                    f"scanned sheet has {len(original_cells)} questions. Every "
                    "question on the paper has to be answered as it was written."
                ),
                "errors": {"sheet": f"{key} has {len(cells)} of {len(original_cells)}"},
            }
        # Multi-answer is a property of the paper, not of the edit, and it is read off
        # the sheet that was scanned so a hand-corrected sheet cannot quietly turn a
        # two-option question into a single one.
        #
        # Read from the container rather than from the block. The flag is written
        # beside the blocks, as `answer_block["multiple_answer"]`, because it belongs
        # to the whole paper — every subject on it is printed the same way. A block
        # carries only its subject and its answers, so asking a block whether the
        # paper takes two bubbles always says no, and on a two-bubble paper every hand
        # correction of a two-bubble question would be refused as a double fill.
        allows_multiple = _stored_allows_multiple(stored_container, original)
        # Read once per block: the letters on the bubbles are the same on every
        # question of it, and this is a fact about the paper, not about a cell.
        options = _sheet_option_values(original_cells, _printed_option_labels(exam, key))
        cleaned = []
        for index, cell in enumerate(cells):
            value = str(cell or "").strip()
            if not value:
                cleaned.append("")
                continue
            if not options:
                return None, {
                    "message": (
                        f"Block {key} has no bubbles to choose from — the paper "
                        "was printed without option letters and nothing was read "
                        "on it — so there is nothing on it that can be corrected."
                    ),
                    "errors": {"sheet": f"{key} has no options"},
                }
            # A cell can hold more than one bubble on a multi-answer question,
            # written as '1-2'. Each is checked on its own so a cell with one
            # good option and one impossible one is refused rather than quietly
            # keeping the half that reads.
            parts = [part.strip() for part in value.replace(",", "-").split("-")]
            parts = [part for part in parts if part]
            if any(part not in options for part in parts):
                return None, {
                    "message": (
                        f"Question {index + 1} of {key} was answered {value!r}, "
                        f"which is not one of the bubbles this block has "
                        f"({', '.join(options)})."
                    ),
                    "errors": {"sheet": f"{key} question {index + 1}"},
                }
            # Two bubbles where the paper has room for one is a paper the scanner
            # did not read, not a correction: which of the two was meant is
            # something only the person holding it can say.
            if len(parts) > 1 and not allows_multiple:
                return None, {
                    "message": (
                        f"Question {index + 1} of {key} was answered {value!r}, but "
                        "this paper allows only one answer per question."
                    ),
                    "errors": {"sheet": f"{key} question {index + 1}"},
                }
            cleaned.append(value)
        sheet["answer_block"][key]["answer"] = cleaned
    return sheet, None


def _transferable_blocks(exam, sheet, student, set_name):
    """The blocks a moved answer could go out of, and the ones it could go into.

    Out of: a block filled in for a subject this student does not take. Those are
    the answers the scan could not account for, because no mark on this paper can
    be the student's own work in a subject they were never taking.

    Into: a block this student does take that they left blank, and which has a
    key of its own for the set being graded. Blank matters, because a block that
    was answered has already been credited to that subject and putting a second
    set of answers in it would count one subject twice. A key matters, because
    that is what the moved answers will be read against.

    The question count sent out is the key's, not the sheet's. A block the
    student left blank has no bubbles on it, so counting the sheet would report
    the very block that needs a partner as having no questions in it, and the
    pairing would be refused for a block that is perfectly good.

    Neither side is guessed at from the other. A filled block and a blank block
    are told apart by what is on the paper, and pairing them up is a decision the
    person makes, because nothing in a scanned sheet says which subject the
    bubbles in a block were written for.
    """
    container = sheet.get("answer_block")
    if not isinstance(container, dict):
        return [], []
    taken = _taken_subject_labels(student)
    sources = []
    targets = []
    for key in sorted(container):
        block = container[key]
        if not isinstance(block, dict) or not key.startswith("block_"):
            continue
        subject = str(block.get("subject") or "").strip()
        if not subject:
            continue
        cells = block.get("answer")
        cells = cells if isinstance(cells, list) else []
        if any(str(cell or "").strip() for cell in cells) and subject.lower() not in taken:
            sources.append(
                {
                    "block": key,
                    "subject": subject,
                    "answered": sum(1 for cell in cells if str(cell or "").strip()),
                    "length": len(cells),
                }
            )
        elif not any(str(cell or "").strip() for cell in cells) and subject.lower() in taken:
            key_block = _block_key_for(exam, set_name, subject)
            if key_block is not None:
                targets.append(
                    {
                        "block": key,
                        "subject": subject,
                        "length": len(key_block.get("answer") or []),
                    }
                )
    return sources, targets


def _resolve_transfers(exam, sheet, student, set_name, raw):
    """Check the moves asked for, and hand back the ones that may be made.

    Read as pairs of blocks rather than as a yes or no on the whole sheet, so one
    block can be moved and another waited on, and so a block can only ever be
    moved into a block the student was actually taking. Anything that is not a
    list of pairs is treated as no moves asked for, which leaves the sheet graded
    the way it would have been without this.

    Every condition here is one that can be checked from the sheet and the
    record, so a move that is refused is refused for a reason the person can be
    told rather than for a guess.
    """
    empty = ([], None)
    if not isinstance(raw, list) or not raw:
        return empty
    container = sheet.get("answer_block")
    if not isinstance(container, dict):
        return empty
    taken = _taken_subject_labels(student)
    sources, targets = _transferable_blocks(exam, sheet, student, set_name)
    source_by_block = {item["block"]: item for item in sources}
    target_by_block = {item["block"]: item for item in targets}
    used = set()
    transfers = []
    for item in raw:
        if not isinstance(item, dict):
            return ([], {"message": "A move has to name the blocks it moves between.", "errors": {}})
        from_block = str(item.get("from") or "").strip()
        to_block = str(item.get("to") or "").strip()
        if not from_block or not to_block:
            return (
                [],
                {
                    "message": "A move has to name both the block the answers are in and the block they belong to.",
                    "errors": {"transfers": "required"},
                },
            )
        if from_block in used or to_block in used:
            return (
                [],
                {
                    "message": "A block can only be used in one move, so no two moves can share a block.",
                    "errors": {"transfers": "a block was named twice"},
                },
            )
        source = source_by_block.get(from_block)
        if source is None:
            return (
                [],
                {
                    "message": (
                        f"The answers can only be moved out of a block filled in for "
                        f"a subject {student.name} does not take, and block "
                        f"{from_block} is not one."
                    ),
                    "errors": {"transfers": f"{from_block} cannot be moved from"},
                },
            )
        target = target_by_block.get(to_block)
        if target is None:
            return (
                [],
                {
                    "message": (
                        f"The answers can only be moved into a blank block for a "
                        f"subject {student.name} does take that has an answer key for "
                        f"set {set_name}, and block {to_block} is not one."
                    ),
                    "errors": {"transfers": f"{to_block} cannot be moved into"},
                },
            )
        if source["length"] != target["length"]:
            return (
                [],
                {
                    "message": (
                        f"{source['subject']} has {source['length']} questions and "
                        f"{target['subject']} has {target['length']}, so the answers "
                        "do not line up and cannot be moved between them."
                    ),
                    "errors": {"transfers": f"{source['subject']} and {target['subject']} do not have the same number of questions"},
                },
            )
        used.add(from_block)
        used.add(to_block)
        transfers.append(
            {
                "block": from_block,
                "fromBlock": from_block,
                "fromSubject": source["subject"],
                "toBlock": to_block,
                "toSubject": target["subject"],
            }
        )
    return (transfers, None)


def _move_block_answers(sheet, transfers):
    """A copy of the sheet with the named blocks' answers moved between them.

    The subject names stay where they are printed. A block is only ever emptied
    and a block the student was actually taking is only ever filled, so the sheet
    still shows what was written on it and the mark still says which subject each
    block was read as. What changes is which bubbles are in which block, and the
    note records the move so that a mark is not left to be read off a paper that
    no longer looks the way the mark was made.
    """
    container = sheet.get("answer_block")
    if not isinstance(container, dict):
        return sheet
    blocks = {key: dict(value) if isinstance(value, dict) else value for key, value in container.items()}
    for item in transfers:
        source = blocks.get(item["fromBlock"])
        target = blocks.get(item["toBlock"])
        if not isinstance(source, dict) or not isinstance(target, dict):
            continue
        blocks[item["fromBlock"]] = {**source, "answer": []}
        blocks[item["toBlock"]] = {**target, "answer": list(source.get("answer") or [])}
    return {**sheet, "answer_block": blocks}


def _grade_outcome_message(student, dropped, left_out, mark, transfers=()):
    """What was decided, in one line, in the order a person needs to hear it."""
    if mark.refused_reason:
        return f"Sheet still refused: {mark.get_refused_reason_display()}"
    parts = [f"Graded for {student.name}"]
    for item in transfers:
        parts.append(
            f"moved the {item['fromSubject']} answers into {item['toSubject']}"
        )
    if dropped:
        parts.append(
            f"left {', '.join(dropped)} out of the mark — this class does not offer "
            f"{'it' if len(dropped) == 1 else 'them'}"
        )
    if left_out:
        parts.append(
            f"left {', '.join(left_out)} out of this mark — this class teaches "
            f"{'it' if len(left_out) == 1 else 'them'}, but the student is not "
            "recorded as taking them, and the record was not changed"
        )
    return "; ".join(parts)


def _blank_blocks_for_subjects(sheet, names):
    """A copy of the sheet with the named subjects' blocks emptied.

    The block keeps its subject and its position; only the bubbles are cleared.
    That is the difference between "this was answered and is not counted" and
    "this was never answered", and the refused page shows a blank block beside
    the note saying which subject it was, so a mark smaller than the paper can
    be read off the sheet itself.
    """
    wanted = {name.strip().lower() for name in names}
    container = sheet.get("answer_block")
    if not isinstance(container, dict):
        return sheet
    blocks = {}
    for key, block in container.items():
        if (
            isinstance(block, dict)
            and str(block.get("subject") or "").strip().lower() in wanted
        ):
            block = {**block, "answer": []}
        blocks[key] = block
    return {**sheet, "answer_block": blocks}


def _grade_refused_row(exam, student, row, sheet, set_name, dropped=()):
    """Grade a corrected sheet, rewriting the refused row into the mark.

    The row is rewritten in place rather than written into the student and set's
    slot, because the refused row usually is not in that slot: a sheet refused
    for having no student, and every row carried over from the old refusals
    table, both sit outside it with a null student. Grading those by slot would
    leave the refused row behind as a second copy of the same sheet, still
    listed as refused, for the same roll and the same exam.

    Keeping the row's own identity is also what lets the audit entry point at
    the sheet that was fixed and what the page refreshes back to.
    """
    exam_dict = exam_dict_of(exam)
    evaluated = evaluate_omr_mark(
        exam_dict,
        {
            "answers": sheet,
            "questionSet": set_name,
            "set": set_name,
            "roll": row.roll,
            "answerName": row.answer_name,
            "examId": exam.pk,
            # The block for a subject this class does not teach, or one a person
            # left out of this mark, is not the student's to answer, so its
            # answers are not read at all. They stay on the sheet: removing them
            # from the mark is not the same as pretending they were never filled
            # in, and the note says which they were.
            #
            # Named here rather than taken off the exam's subject list, because a
            # block's key is its position in that list. A subject taken off the
            # list would move every block after it along by one, and the sheet's
            # stored answers would then be read against the wrong key, quietly
            # losing the marks for every subject printed after it.
            "excludedSubjects": list(dropped or ()),
        },
    )
    # A sheet that comes back with nothing on it is graded as the zero it is
    # rather than left refused. A sheet that cannot be scored because the exam has
    # no answer key never reaches this point: the guard above turns it away with
    # a message saying the key has to be filled in, so grading zero is never a
    # substitute for a missing key. What reaches here with nothing scorable is a
    # student who filled in no bubble, which is an answer, and refusing it would
    # strand a sheet with nothing wrong with it and nobody to fix.
    row.exam = exam
    row.student = student
    row.question_set = set_name
    row.roll = row.roll if row.roll is not None else _int_or_none(row.scanned_roll)
    row.student_name = student.name
    row.answers = sheet
    row.evaluated_by_omr = True
    row.correct_count = evaluated.get("correctCount") or 0
    row.wrong_count = evaluated.get("wrongCount") or 0
    row.skipped_count = evaluated.get("skippedCount") or 0
    row.marks_obtained = evaluated.get("marksObtained") or 0
    row.total_marks = evaluated.get("totalMarks") or 0
    row.grade = evaluated.get("grade") or ""
    row.subject_marks = evaluated.get("subjectMarks") or {}
    row.question_details = evaluated.get("questionDetails") or {}
    row.refused_reason = None
    row.scanned_exam_id = exam.pk
    row.save()
    return row


class OmrRefusedCountsView(EnvelopeMixin, APIView):
    """GET: how many refused scans each exam has, for the exam list.

    The exam list shows every exam at once, so asking each one separately would
    mean a request per row. This is the same answer in one aggregate.

    It also reports sheets belonging to no exam, which no other endpoint can: a
    sheet whose exam number names nothing has no exam to sit against in the list.
    A scan cannot produce one any more, because a sheet naming no exam is turned
    away rather than filed, but rows from before that still exist and would
    otherwise be stored and never seen.
    """

    permission_classes = REFUSED_PERMISSION_CLASSES

    def get(self, request):
        counts = (
            OmrMark.objects.filter(refused_reason__isnull=False)
            .annotate(key=Coalesce(F("exam_id"), F("scanned_exam_id")))
            .exclude(key__isnull=True)
            .values("key", "refused_reason")
            .annotate(count=Count("id"))
        )
        grouped: dict = {}
        for entry in counts:
            bucket = grouped.setdefault(entry["key"], {"examId": entry["key"], "total": 0, "reasons": {}})
            bucket["total"] += entry["count"]
            bucket["reasons"][str(entry["refused_reason"])] = entry["count"]
        known = set(
            Exam.objects.filter(pk__in=list(grouped)).values_list("pk", flat=True)
        )
        unmatched = sum(
            entry["total"] for exam_id, entry in grouped.items() if exam_id not in known
        )
        rows = [grouped[key] for key in sorted(grouped) if key in known]
        return ok(
            {"rows": rows, "total": sum(row["total"] for row in rows), "unmatchedTotal": unmatched},
            message="Refused OMR counts retrieved",
        )


class OmrAnswerKeysView(EnvelopeMixin, APIView):
    def get(self, request, examId):
        exam = Exam.objects.filter(pk=examId).first()
        if not exam:
            return Response(
                {"success": False, "message": "OMR exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        return ok(exam.answer_keys or {}, message="Answer keys retrieved")

    def post(self, request, examId):
        exam = Exam.objects.filter(pk=examId).first()
        if not exam:
            return Response(
                {"success": False, "message": "OMR exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        next_keys = _merge_answer_keys(
            exam_dict_of(exam), exam.answer_keys or {}, request.data.get("keys") or {}
        )
        exam.answer_keys = next_keys
        exam.save(update_fields=["answer_keys"])
        return ok(next_keys, message="Answer keys saved")


class OmrAnswerKeysSaveView(EnvelopeMixin, APIView):
    def post(self, request):
        exam = Exam.objects.filter(pk=request.data.get("examId")).first()
        if not exam:
            return Response(
                {"success": False, "message": "OMR exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        next_keys = _merge_answer_keys(
            exam_dict_of(exam), exam.answer_keys or {}, request.data.get("keys") or {}
        )
        exam.answer_keys = next_keys
        exam.save(update_fields=["answer_keys"])
        return ok(next_keys, message="Answer keys saved")


def _merge_answer_keys(exam, current, incoming):
    """Merge the submitted block keys into the exam's stored keys.

    Only blocks the exam actually has are taken, so a stale or hand-written
    payload cannot smuggle in a block key that would never be graded. A block
    whose answers all come back empty clears that block instead of being stored
    as an empty one, which is how a key gets withdrawn.
    """
    blocks = omr_blocks(exam)
    by_key = {b["key"]: b for b in blocks}
    valid = set(by_key)
    next_keys = dict(current or {})
    for set_name, container in (incoming or {}).items():
        if not isinstance(container, dict):
            continue
        set_obj = dict(next_keys.get(set_name) or {})
        for key, raw in container.items():
            if key == "multiple_answer" or key not in valid:
                continue
            block = by_key[key]
            cells = []
            answers = (raw.get("answer") if isinstance(raw, dict) else None) or []
            for index in range(block["count"]):
                options = sorted(parse_option_value(answers[index] if index < len(answers) else None))
                cells.append("-".join(options))
            if any(cells):
                set_obj[key] = {"subject": block["subject"], "answer": cells}
            else:
                # Every answer cleared: withdraw the key rather than store an
                # empty one that would read as a key with no correct answers.
                set_obj.pop(key, None)
        # A set keeps its identity as long as the exam still has blocks, even
        # when every answer was cleared, so the editor can re-enter them.
        if set_obj or valid:
            next_keys[set_name] = set_obj
        else:
            next_keys.pop(set_name, None)
    return next_keys


# Payload keys that only describe the paper. An exam reads every one of these
# off its template now, so an update must not write them onto the row: they are
# not fields, and setting one would only shadow the template. `totalSets` is
# deliberately absent - how many copies were printed belongs to the sitting.
DERIVED_FROM_TEMPLATE = frozenset(
    (
        "fullMarks",
        "mcqFullMarks",
        "writtenFullMarks",
        "mcqTotal",
        "writtenTotal",
        "passMarks",
        "mcqPassMarks",
        "writtenPassMarks",
        "passRule",
        "totalQuestions",
        "perMcqMarks",
        "perMcqNegativeMarks",
        "subjectName",
        "subjects",
        "type",
        "templateId",
    )
)


def _template_option_labels(template):
    """The letters a template's bubbles carry — see ``omr_blocks``.

    Kept as a name of its own because the layout reads it once for every block,
    and this file must not be the only place the letters are worked out.
    """
    return template_option_labels(template)


def template_layout_of(exam):
    """Read a template's sheet geometry: block height, bubble layout, multi-answer."""
    template = exam.template
    if template is None:
        return {}
    return {
        "rows": int(to_number(template.rows)),
        "optionsPerRow": int(to_number(template.options_per_row)),
        "optionLabels": _template_option_labels(template),
        "multiple": bool(template.multiple),
        # A split subject's sub-block starts, keyed by subject name, so an exam
        # whose own snapshot predates the field still numbers its sheet the way
        # the template intends.
        "subBlockStarts": {
            s.subject: clean_sub_block_starts(s.sub_block_starts)
            for s in template.subjects.all()
        },
    }


def exam_subjects_of(exam):
    """The exam's subject list, backfilled with the template's layout settings.

    An exam created before this snapshot existed has no rows/multiple of its own,
    so those are read from the template it came from. Without this the sheet
    preview had to guess a block height and, worse, could disagree with how the
    paper was actually graded.
    """
    subjects = [dict(s) for s in (exam.subjects or []) if isinstance(s, dict)]
    if not subjects:
        return subjects
    layout = template_layout_of(exam)
    if not layout:
        return subjects
    needs_layout = any(
        s.get("rows") in (None, "") or s.get("multiple") is None for s in subjects
    )
    if not needs_layout and all(s.get("subBlockStarts") for s in subjects):
        return subjects
    for subject in subjects:
        name = str(subject.get("subject") or "")
        subject.setdefault("rows", layout.get("rows", 0))
        subject.setdefault("multiple", layout.get("multiple", False))
        subject.setdefault("optionsPerRow", layout.get("optionsPerRow", 0))
        subject.setdefault("optionLabels", layout.get("optionLabels") or [])
        if not subject.get("startingNumber"):
            # A zero/absent start means "continue from the previous block",
            # which omr_blocks resolves against the running cursor.
            subject["startingNumber"] = 0
        if not subject.get("subBlockStarts"):
            subject["subBlockStarts"] = clean_sub_block_starts(
                (layout.get("subBlockStarts") or {}).get(name)
            )
    return subjects


def exam_dict_of(exam):
    data = {
        "examName": exam.exam_name,
        "examDate": as_date_iso(exam.exam_date),
        "unitId": exam.unit.public_id if exam.unit else "",
        "batchId": exam.batch.public_id if exam.batch else "",
        "subject": exam.subject,
        "type": OMR_TYPE_MAP_REV.get(exam.type, exam.type),
        "totalQuestions": to_number(exam.total_questions),
        "perMcqMarks": decimal_to_number(exam.per_mcq_marks),
        "perMcqNegativeMarks": decimal_to_number(exam.per_mcq_negative_marks),
        "totalSets": exam.total_sets,
        "mcqTotal": decimal_to_number(exam.total_mcq_marks),
        "writtenTotal": decimal_to_number(exam.total_written_marks),
        "totalMarks": decimal_to_number(exam.total_marks),
        "passMarks": decimal_to_number(exam.pass_marks),
        "passRule": exam.pass_rule,
        "status": OMR_STATUS_MAP_REV.get(exam.status, exam.status),
        "answerKeys": exam.answer_keys or {},
        "subjects": exam_subjects_of(exam),
    }
    layout = template_layout_of(exam)
    for key in ("rows", "optionsPerRow", "optionLabels", "multiple"):
        if key in layout:
            data[key] = layout[key]
    return data


def evaluate_omr_mark_exam(exam_dict, payload):
    # Kept as a thin alias so the OMR mark/upload views and the result views all
    # grade through the one implementation in enrichment.py. Two divergent copies
    # of this logic previously meant answer-key rules could differ per endpoint.
    return evaluate_omr_mark(exam_dict, payload)


class OmrUploadView(EnvelopeMixin, APIView):
    def post(self, request, examId):
        exam = Exam.objects.filter(pk=examId).first()
        if not exam:
            return Response(
                {"success": False, "message": "OMR exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        csv = str(request.data.get("csv") or "")
        lines = [line for line in csv.split("\n") if line.strip()]
        if len(lines) < 2 or not lines[0]:
            return ok(
                {
                    "created": 0,
                    "errors": [{"row": 1, "reason": "File must have a header row and at least one data row"}],
                },
                message="0 marks created",
            )
        header = []
        for h in lines[0].split(","):
            header.append(h.strip().lower().lstrip('"').rstrip('"'))
        exam_dict = exam_dict_of(exam)
        errors = []
        created = 0
        for i in range(1, len(lines)):
            line = lines[i]
            if not line:
                continue
            parts = split_csv_line(line)
            row = {}
            for idx, col in enumerate(header):
                row[col] = str(parts[idx] if idx < len(parts) else "").strip()
            roll = row.get("roll", "").strip()
            if not roll:
                errors.append({"row": i + 1, "reason": "missing roll"})
                continue
            student = Student.find(roll)
            if not student:
                errors.append({"row": i + 1, "reason": f"Unknown roll {roll}"})
                continue
            set_name = row.get("set") or row.get("question_set") or "1"
            student_name = row.get("student_name") or row.get("name") or student.name
            answers_csv = row.get("answers", "")
            try:
                roll_int = int(roll)
            except ValueError:
                roll_int = None
            if answers_csv:
                # The cell holds the same block JSON the API stores, so a CSV
                # upload and a manual mark entry produce identical records.
                try:
                    parsed_answers = json.loads(answers_csv)
                except json.JSONDecodeError as exc:
                    errors.append(
                        {"row": i + 1, "reason": f"answers column is not valid JSON ({exc.msg})"}
                    )
                    continue
                if not isinstance(parsed_answers, dict):
                    errors.append({"row": i + 1, "reason": "answers column must be a JSON object"})
                    continue
                evaluated = evaluate_omr_mark_exam(
                    exam_dict,
                    {
                        "questionSet": set_name,
                        "answers": parsed_answers,
                        "answerName": row.get("answer_name", "").strip(),
                    },
                )
                defaults = {
                    "roll": roll_int,
                    "student_name": student_name,
                    "answers": evaluated["answers"],
                    "answer_name": str(row.get("answer_name", "").strip() or ""),
                    "evaluated_by_omr": True,
                    "correct_count": evaluated["correctCount"],
                    "wrong_count": evaluated["wrongCount"],
                    "skipped_count": evaluated["skippedCount"],
                    "marks_obtained": evaluated["marksObtained"],
                    "total_marks": evaluated["totalMarks"],
                    "grade": evaluated["grade"],
                    "subject_marks": evaluated.get("subjectMarks") or {},
                    "question_details": evaluated.get("questionDetails") or {},
                }
            else:
                marks_val = to_number(row.get("marks"))
                total_q = to_number(exam.total_questions)
                defaults = {
                    "roll": roll_int,
                    "student_name": student_name,
                    "answers": {},
                    "answer_name": str(row.get("answer_name", "").strip() or ""),
                    "evaluated_by_omr": False,
                    "correct_count": 0,
                    "wrong_count": 0,
                    "skipped_count": 0,
                    "marks_obtained": marks_val,
                    "total_marks": total_q,
                    "grade": grade_for(marks_val, total_q or 1),
                    "subject_marks": {},
                    "question_details": {},
                }
            # An uploaded row fills the slot a refused scan of that student and
            # set occupies, so the upload clears the refusal like a hand entry.
            OmrMark.objects.update_or_create(
                exam=exam,
                student=student,
                question_set=set_name,
                defaults={**defaults, "refused_reason": None},
            )
            created += 1
        return ok({"created": created, "errors": errors}, message=f"{created} marks created")


class OmrReportView(EnvelopeMixin, APIView):
    def get(self, request, examId):
        exam = Exam.objects.filter(pk=examId).first()
        if not exam:
            return Response(
                {"success": False, "message": "OMR exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        marks = (
            OmrMark.objects.filter(exam=exam, refused_reason__isnull=True)
            .select_related("student")
        )
        rows = []
        for m in marks:
            batch_id = m.student.batch.public_id if m.student and m.student.batch else ""
            rows.append(
                {
                    "position": 0,
                    "roll": "" if m.roll is None else str(m.roll),
                    "studentId": str(m.student_id) if m.student_id else None,
                    "studentName": m.student_name,
                    "questionSet": m.question_set,
                    "evaluatedByOmr": m.evaluated_by_omr,
                    "correctCount": m.correct_count,
                    "wrongCount": m.wrong_count,
                    "skippedCount": m.skipped_count,
                    "marksObtained": decimal_to_number(m.marks_obtained),
                    "totalMarks": decimal_to_number(m.total_marks),
                    "batchId": batch_id,
                }
            )
        params = request.query_params
        if params.get("batchId"):
            rows = [r for r in rows if r["batchId"] == params["batchId"]]
        order = str(params.get("order") or "merit")
        if order == "roll":
            rows.sort(key=lambda r: r["roll"])
        else:
            rows.sort(key=lambda r: (r["marksObtained"], r["roll"]), reverse=True)
        for index, row in enumerate(rows):
            row["position"] = index + 1
        if params.get("top"):
            rows = rows[: int(params["top"])]
        return ok(rows, message="OMR report retrieved")


class OmrSyncToResultsView(EnvelopeMixin, APIView):
    def post(self, request):
        payload = request.data
        exam = Exam.objects.filter(pk=payload.get("examId")).first()
        if not exam:
            return Response(
                {"success": False, "message": "OMR exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        marks = (
            OmrMark.objects.filter(exam=exam, refused_reason__isnull=True)
            .select_related("student")
        )
        full_marks = to_number(exam.total_mcq_marks)
        entries = [
            {
                "studentId": str(m.student_id) if m.student_id else None,
                "studentName": m.student_name,
                "mcqMarks": decimal_to_number(m.marks_obtained),
                "writtenMarks": 0,
                "marksObtained": decimal_to_number(m.marks_obtained),
                "remarks": "via OMR" if m.evaluated_by_omr else "manual entry",
            }
            for m in marks
        ]
        target_exam_id = payload.get("targetExamId") or payload.get("resultId")
        # The result is the exam now, so a result id is just another way of
        # naming the same row. Without one, fall back to the exam that owns the
        # scanned marks, which is what a standalone sync is always about. The
        # paper is what told those exams apart, not a subject column: the
        # subject list now comes off the template.
        target = (
            Exam.objects.filter(pk=target_exam_id).first()
            if target_exam_id
            else Exam.objects.filter(
                exam_name=exam.exam_name, template=exam.template
            ).first()
        )
        if target_exam_id and not target:
            return Response(
                {"success": False, "message": "Exam not found", "errors": {}},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        if target is None:
            return Response(
                {
                    "success": False,
                    "message": "Create the exam before syncing marks into it",
                    "errors": {},
                },
                status=http_status.HTTP_404_NOT_FOUND,
            )
        split = bool(target.total_mcq_marks or target.total_written_marks)
        self._replace_entries(target, entries, split)
        # The MCQ half is what a scan carries, so that is what is written. The
        # total is derived from the two halves and so cannot be assigned, and the
        # written half is deliberately left alone: a sync of MCQ sheets must not
        # erase what the paper was worth on the script side.
        target.total_mcq_marks = full_marks
        target.save()
        # A scan is only half of a combined paper, so this call is told the
        # written half did not arrive with it. It decides whether anything may be
        # texted; on a MCQ-only paper it sends, on a combined one it waits for the
        # script to be entered.
        auto_sms = auto_send(
            target,
            student_ids=[e["studentId"] for e in entries],
            written_available=False,
        )
        return ok(
            {**enrich_result_record(result_base_dict(target)), "autoSms": auto_sms},
            message=f'Synced OMR marks into "{target.exam_name}"',
        )

    @staticmethod
    def _replace_entries(result, entries, split):
        ResultEntry.objects.filter(result=result).delete()
        for entry in entries:
            student = Student.find(entry["studentId"])
            if not student:
                continue
            ResultEntry.objects.create(
                result=result,
                student=student,
                student_name=entry.get("studentName") or student.name,
                mcq_marks=to_number(entry.get("mcqMarks")),
                written_marks=to_number(entry.get("writtenMarks")),
                marks_obtained=entry.get("marksObtained") or to_number(entry.get("mcqMarks")),
                remarks=entry.get("remarks") or "",
            )


# ---------------------------------------------------------------------------
# Exam templates (paper layouts)
# ---------------------------------------------------------------------------
class ExamTemplateFrontSerializer(serializers.Serializer):
    id = serializers.SerializerMethodField()
    name = serializers.CharField()
    omrSet = serializers.SerializerMethodField()
    mode = serializers.ChoiceField(
        choices=ExamTemplate.Mode.choices, required=False, allow_blank=True
    )
    rows = serializers.SerializerMethodField()
    optionsPerRow = serializers.SerializerMethodField()
    optionLabels = serializers.SerializerMethodField()
    multiple = serializers.SerializerMethodField()
    scannerInfo = serializers.SerializerMethodField()
    subjects = serializers.SerializerMethodField()
    createdAt = serializers.SerializerMethodField()
    updatedAt = serializers.SerializerMethodField()

    MAX_ROWS = 200
    MAX_OPTIONS_PER_ROW = 10

    def validate(self, attrs):
        # create()/update() read the raw payload from context, so the ChoiceField
        # on `mode` never runs. Validate it here instead of trusting the client.
        payload = self.context.get("payload") or {}
        mode = payload.get("mode")
        if mode is not None and mode not in ExamTemplate.Mode.values:
            raise serializers.ValidationError(
                {"mode": [f'"{mode}" is not a valid template type.']}
            )

        rows = to_number(payload.get("rows", 0))
        per_row = to_number(payload.get("optionsPerRow", 0))
        if payload.get("rows") is not None and not 1 <= rows <= self.MAX_ROWS:
            raise serializers.ValidationError(
                {"rows": [f"Rows must be between 1 and {self.MAX_ROWS}."]}
            )
        if payload.get("optionsPerRow") is not None and not 2 <= per_row <= self.MAX_OPTIONS_PER_ROW:
            raise serializers.ValidationError(
                {
                    "optionsPerRow": [
                        f"Options per row must be between 2 and {self.MAX_OPTIONS_PER_ROW}."
                    ]
                }
            )

        labels = payload.get("optionLabels")
        if isinstance(labels, list) and labels:
            if len(labels) != per_row:
                raise serializers.ValidationError(
                    {
                        "optionLabels": [
                            f"Got {len(labels)} labels but options per row is {per_row}."
                        ]
                    }
                )
            for idx, label in enumerate(labels, start=1):
                if not str(label or "").strip():
                    raise serializers.ValidationError(
                        {"optionLabels": [f"Label {idx} cannot be empty."]}
                    )
        return attrs

    def get_rows(self, obj):
        return int(obj.rows or 0)

    def get_optionsPerRow(self, obj):
        return int(obj.options_per_row or 0)

    def get_optionLabels(self, obj):
        return self._labels_for(obj)

    def get_multiple(self, obj):
        return obj.multiple

    def get_scannerInfo(self, obj):
        # Legacy rows were added before the column existed, and a client can
        # still post a null, so the blob is normalised on the way out too. The
        # scanner reads a dict, never null.
        return self._clean_scanner_info(obj.scanner_info)

    @staticmethod
    def _labels_for(obj):
        """The same letters the paper is laid out from, not a second reading."""
        return _template_option_labels(obj)

    def get_id(self, obj):
        return obj.pk

    def get_omrSet(self, obj):
        try:
            return int(float(obj.omr_set))
        except (TypeError, ValueError):
            return obj.omr_set or ""

    def get_subjects(self, obj):
        return [
            {
                "subject": s.subject,
                "totalQuestions": s.total_questions,
                "startingNumber": s.starting_number,
                "subBlockStarts": s.sub_block_starts or [],
                "perMcqMarks": decimal_to_number(s.per_mcq_marks),
                "passMarks": decimal_to_number(s.pass_marks),
                "negativeMark": decimal_to_number(s.negative_mark),
                "passMode": "combined" if s.pass_mode == "combined" else "separate",
                "writtenFullMarks": decimal_to_number(s.written_full_marks),
                "writtenPassMarks": decimal_to_number(s.written_pass_marks),
            }
            for s in obj.subjects.all()
        ]

    def get_createdAt(self, obj):
        return as_datetime_iso(obj.created_at)

    def get_updatedAt(self, obj):
        return as_datetime_iso(obj.updated_at)

    def create(self, validated_data):
        payload = self.context.get("payload") or {}
        template = ExamTemplate.objects.create(
            name=payload.get("name", ""),
            omr_set=str(payload.get("omrSet") or "1"),
            mode=payload.get("mode") or "mcq",
            rows=int(to_number(payload.get("rows")) or 25),
            options_per_row=int(to_number(payload.get("optionsPerRow")) or 4),
            option_labels=self._clean_labels(payload.get("optionLabels")),
            multiple=bool(payload.get("multiple")),
            scanner_info=self._clean_scanner_info(payload.get("scannerInfo")),
        )
        self._sync_subjects(template, payload.get("subjects") or [])
        return template

    @staticmethod
    def _clean_labels(raw):
        if not isinstance(raw, list):
            return []
        return [str(x).strip() for x in raw if str(x or "").strip()]

    @staticmethod
    def _clean_scanner_info(raw):
        """Keep the scanner blob as a dict, whatever the client sent.

        create() and update() read the raw payload rather than validated_data, so
        a client that omits the key or sends a list would otherwise store it
        as-is and break the scanner on the first read.
        """
        return raw if isinstance(raw, dict) else {}

    def update(self, obj, validated_data):
        payload = self.context.get("payload") or {}
        if "name" in payload:
            obj.name = payload["name"]
        if "omrSet" in payload:
            obj.omr_set = str(payload["omrSet"])
        if "mode" in payload:
            obj.mode = payload["mode"]
        if "rows" in payload:
            obj.rows = int(to_number(payload.get("rows")) or 1)
        if "optionsPerRow" in payload:
            obj.options_per_row = int(to_number(payload.get("optionsPerRow")) or 4)
        if "optionLabels" in payload:
            labels = self._clean_labels(payload.get("optionLabels"))
            obj.option_labels = labels or self._labels_for(obj)
        if "multiple" in payload:
            obj.multiple = bool(payload["multiple"])
        if "scannerInfo" in payload:
            obj.scanner_info = self._clean_scanner_info(payload["scannerInfo"])
        obj.save()
        if "subjects" in payload:
            self._sync_subjects(obj, payload["subjects"])
        return obj

    def _clean_sub_starts(self, raw):
        """Normalise the per-subject sub-block starts to a list of ints.

        Length is kept on purpose: the value at index N belongs to a specific
        block, so a blank there has to stay in place as 0 ("carry on from the
        block above") rather than being squeezed out and shifting every later
        sub-block up one slot.
        """
        if not isinstance(raw, (list, tuple)):
            return []
        starts = []
        for value in raw:
            start = int(to_number(value) or 0)
            starts.append(start if start > 0 else 0)
        return starts

    @staticmethod
    def _clean_pass_mode(raw, can_split=True):
        """Map the API's passMode onto the stored value.

        Only an explicit `combined` asks for one bar across both halves.
        `separate`, the old name for it (`any`), and a missing value all store
        `separate`, which is the stricter reading and matches the field default.
        """
        if not can_split:
            return ExamTemplateSubject.PassMode.COMBINED
        if str(raw or "").strip().lower() == "combined":
            return ExamTemplateSubject.PassMode.COMBINED
        return ExamTemplateSubject.PassMode.SEPARATE

    def _sync_subjects(self, template, subjects):
        # Separate or combined only means something on a paper that has both
        # halves. An MCQ-only or CQ-only template has nothing to split, so it
        # always stores `combined` whatever the client sent.
        can_split = template.mode == ExamTemplate.Mode.MCQ_CQ
        ExamTemplateSubject.objects.filter(template=template).delete()
        for s in subjects:
            ExamTemplateSubject.objects.create(
                template=template,
                subject=str(s.get("subject") or ""),
                total_questions=to_number(s.get("totalQuestions")),
                starting_number=int(to_number(s.get("startingNumber")) or 0),
                sub_block_starts=self._clean_sub_starts(s.get("subBlockStarts")),
                per_mcq_marks=to_number(s.get("perMcqMarks")),
                pass_marks=to_number(s.get("passMarks")),
                negative_mark=to_number(s.get("negativeMark")),
                pass_mode=self._clean_pass_mode(s.get("passMode"), can_split),
                written_full_marks=to_number(s.get("writtenFullMarks")),
                written_pass_marks=to_number(s.get("writtenPassMarks")),
            )


class ExamTemplateViewSet(EnvelopeMixin, ModelViewSet):
    queryset = ExamTemplate.objects.prefetch_related("subjects").order_by("name")
    serializer_class = ExamTemplateFrontSerializer
    lookup_field = "pk"

    def list(self, request, *args, **kwargs):
        # get_queryset() clones the queryset (self.queryset.all()), so its result
        # cache is never shared. Using self.queryset directly pinned the first
        # response in memory and every later list call replayed those stale rows.
        return ok(
            ExamTemplateFrontSerializer(self.get_queryset(), many=True).data,
            message="Exam templates retrieved",
        )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(
            data=request.data, context={"payload": request.data}
        )
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        return ok(
            ExamTemplateFrontSerializer(obj).data, message="Exam template created", status=201
        )

    def update(self, request, *args, **kwargs):
        obj = self.get_object()
        serializer = self.get_serializer(
            obj, data=request.data, partial=True, context={"payload": request.data}
        )
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        return ok(ExamTemplateFrontSerializer(obj).data, message="Exam template updated")

    def destroy(self, request, *args, **kwargs):
        obj = self.get_object()
        obj.delete()
        return ok(None, message="Exam template deleted")