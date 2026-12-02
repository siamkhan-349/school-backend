"""Create the demo logins the school hands out at presentations.

    python manage.py seed_demo_accounts            # create what is missing
    python manage.py seed_demo_accounts --reset    # also reset their passwords

Every account is idempotent by username. Role, status and the super-admin
flags are always repaired to the values below, because an install seeded by an
older version shipped ``admin`` as the platform super admin. Passwords are left
alone unless ``--reset`` is given. The monitor ("Live Display") login is the
reason this lives in a command: the public API deliberately refuses to create
monitor accounts, so the only way to add one is on the server.

The institute admin and the platform super admin are separate accounts:

    superadmin  / super123      superadmin (platform: every school, modules)
    admin       / admin123      admin      (this school only)
    accountant  / account123    accountant
    teacher     / teacher123    teacher, linked to the "Demo Teacher" record
    parent      / parent123     parent, linked to the first student
    live        / live123       monitor (Live Display)
"""

from django.core.management.base import BaseCommand

from accounts.models import User

DEMO = [
    ("superadmin", "super123", "Super Admin", User.Role.SUPERADMIN),
    ("admin", "admin123", "Admin", User.Role.ADMIN),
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
            is_super = role == User.Role.SUPERADMIN
            user = User.objects.filter(username__iexact=username).first()
            created = user is None
            if created:
                user = User(username=username)

            # Always repair role and flags: an `admin` promoted to superadmin by
            # an older seed must be demoted, and the separate superadmin must
            # carry the platform flags. is_staff also gates Django-admin access,
            # so it stays false for every non-super account.
            role_changed = user.role != role
            user.username = user.username or username
            user.name = name
            user.role = role
            user.status = User.Status.ACTIVE
            user.is_active = True
            user.is_staff = is_super
            user.is_superuser = is_super

            if created or options["reset"]:
                user.set_password(password)

            user.save()

            if created:
                self.stdout.write(f"created  {username:11} {role:10} {password}")
            elif options["reset"]:
                self.stdout.write(f"reset    {username:11} {role:10} {password}")
            elif role_changed:
                self.stdout.write(
                    f"repaired {username:11} {role:10} (role was changed; password kept)"
                )
            else:
                self.stdout.write(
                    f"kept     {username:11} {role:10} (use --reset to change the password)"
                )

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
