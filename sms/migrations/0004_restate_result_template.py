from django.db import migrations

# The body a centre gets on a fresh seed, and the one every existing install is
# moved onto. The total is kept at the end deliberately: a guardian reading the
# message needs to see which subjects were failed before they see the sum, and
# the sum alone cannot tell them that.
RESULT_BODY = (
    "Dear guardian, {{studentName}} ({{examName}}) result: {{resultHeadline}}"
    "{{resultNote}} Full result in the parent panel."
)

RESULT_VARIABLES = ["studentName", "examName", "resultHeadline", "resultNote"]


def restate_result_template(apps, schema_editor):
    """Move the shipped Result template onto the subject-wise body.

    Only the built-in template is touched, and only when it still holds the body
    it shipped with. A centre that has since edited the wording keeps their
    version: their copy is theirs, and the reason this is not a plain UPDATE is
    that a result message is read by parents and a silent rewrite would change
    what a school says to them.
    """
    SmsTemplate = apps.get_model("sms", "SmsTemplate")

    OLD_BODY = (
        "Dear guardian, result of {{studentName}} ({{examName}}) has been published. "
        "Grade: {{grade}}, Total: {{total}}/{{fullMarks}}. Download from the parent panel."
    )

    SmsTemplate.objects.filter(public_id="tpl_002", body=OLD_BODY).update(
        body=RESULT_BODY, variables=RESULT_VARIABLES
    )


def noop(apps, schema_editor):
    """Reversing must not put the old one-word total back in a centre's account."""


class Migration(migrations.Migration):

    dependencies = [("sms", "0003_smsbalance")]

    operations = [migrations.RunPython(restate_result_template, noop)]
