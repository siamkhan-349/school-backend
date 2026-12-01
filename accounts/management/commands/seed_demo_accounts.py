"""Create the demo logins the school hands out at presentations.

    python manage.py seed_demo_accounts            # create what is missing
    python manage.py seed_demo_accounts --reset    # also reset their passwords

Every account is idempotent by username: an existing row is left alone (its
password, role and links stay as they are) unless ``--reset`` is passed. The
monitor ("Live Display") login is the reason this lives in a command: the
public API deliberately refuses to create monitor accounts, so the only way to
add one is on the server.

Run it on the box that owns the database (Render Shell / the VPS):

    admin       / admin123      superadmin (skipped when the username is taken)
    accountant  / account123    accountant
    teacher     / teacher123    teacher, linked to the "Demo Teacher" record
    parent      / parent123     parent, linked to the first student
    live        / live123       monitor (Live Display)
"""

from django.core.management.base import BaseCommand

from accounts.models import User

DEMO = [
    ("admin", "admin123", "Admin", User.Role.SUPERADMIN),
    ("accountant", "account123", "Accountant", User.Role.ACCOUNTANT),
    ("teacher", "teacher123", "Teacher / Staff", User.Role.TEACHER),
    ("parent", "parent123", "Parent", User.Role.PARENT),
    ("live", "live123", "Live Display", User.Role.MONITOR),
]


class Command(BaseCommand):
    help = "Create (or reset) the demo logins used for product walkthroughs."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset",
            action="store_true",
            help="also reset the password of an account that already exists",
        )

    def handle(self, *args, **options):
        for username, password, name, role in DEMO:
            user = User.objects.filter(username__iexact=username).first()
            if user is None:
                user = User.objects.create(
                    username=username,
                    name=name,
                    role=role,
                    status=User.Status.ACTIVE,
                )
                user.set_password(password)
                user.save()
                self.stdout.write(f"created  {username:11} {role:10} {password}")
                continue

            if not options["reset"]:
                self.stdout.write(
                    f"kept     {username:11} {user.role:10} (use --reset to change the password)"
                )
                continue

            user.set_password(password)
            user.save(update_fields=["password"])
            self.stdout.write(f"reset    {username:11} {user.role:10} {password}")

        self._link_demo_profiles()

    def _link_demo_profiles(self):
        """Give the demo teacher/parent something to open once, if they have none."""
        from staff.models import Teacher
        from students.models import Student

        teacher_user = User.objects.filter(username__iexact="teacher").first()
        demo_teacher = Teacher.objects.filter(name="Demo Teacher").first()
        if teacher_user and demo_teacher and demo_teacher.user_id != teacher_user.pk:
            demo_teacher.user = teacher_user
            demo_teacher.save(update_fields=["user"])
            self.stdout.write("linked   teacher    -> Demo Teacher")

        parent_user = User.objects.filter(username__iexact="parent").first()
        student = Student.objects.order_by("pk").first()
        if parent_user and student and not parent_user.children_refs:
            parent_user.children_refs = [{"id": student.public_id}]
            parent_user.save(update_fields=["children_refs"])
            self.stdout.write(f"linked   parent     -> {student.name}")
