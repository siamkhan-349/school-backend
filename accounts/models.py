import unicodedata

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models

from core.models import TimeStampedModel


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, username, password, **extra_fields):
        if not username:
            raise ValueError("The Username field must be set")
        user = self.model(username=unicodedata.normalize("NFKC", str(username).strip()), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, username, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(username, password, **extra_fields)

    def create_superuser(self, username, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("role", User.Role.SUPERADMIN)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        return self._create_user(username, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin, TimeStampedModel):
    class Role(models.TextChoices):
        SUPERADMIN = "superadmin", "Superadmin"
        ADMIN = "admin", "Admin"
        TEACHER = "teacher", "Teacher"
        ACCOUNTANT = "accountant", "Accountant"
        PARENT = "parent", "Parent"
        MONITOR = "monitor", "Monitor"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        INACTIVE = "inactive", "Inactive"

    class TablePageSize(models.IntegerChoices):
        """Rows-per-page options offered by every paginated table.

        The ceiling is 200 rather than the paginator's hard ``max_page_size``
        of 500 on purpose: 200 rows is already a screenful of table, and every
        listed screen is either client-sliced or used to a small page.
        """

        TEN = 10, "10"
        FIFTEEN = 15, "15"
        TWENTY_FIVE = 25, "25"
        FIFTY = 50, "50"
        SEVENTY_FIVE = 75, "75"
        ONE_HUNDRED = 100, "100"
        ONE_HUNDRED_FIFTY = 150, "150"
        TWO_HUNDRED = 200, "200"

    username = models.CharField(max_length=150, unique=True, db_index=True)
    password = models.CharField(max_length=128)
    name = models.CharField(max_length=255)
    role = models.CharField(
        max_length=20, choices=Role.choices, default=Role.ADMIN, db_index=True
    )
    phone = models.CharField(max_length=20, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )
    public_id = models.CharField(max_length=64, unique=True, db_index=True)

    profile_content_type = models.ForeignKey(
        ContentType,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    profile_id = models.PositiveIntegerField(null=True, blank=True)
    profile = GenericForeignKey("profile_content_type", "profile_id")

    children = models.ManyToManyField(
        "self", blank=True, symmetrical=False, related_name="parents"
    )

    children_refs = models.JSONField(default=list, blank=True)

    # Rows per page the user picked for paginated tables. Nullable on purpose:
    # NULL means "never chose", which lets each screen fall back to its own
    # historical default instead of forcing one number on everybody.
    table_page_size = models.PositiveSmallIntegerField(
        choices=TablePageSize.choices, null=True, blank=True
    )

    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    objects = UserManager()

    USERNAME_FIELD = "username"
    REQUIRED_FIELDS = ["name"]

    class Meta:
        ordering = ("name",)

    def save(self, *args, **kwargs):
        import uuid

        if not self.public_id:
            self.public_id = f"cu_{uuid.uuid4().hex[:10]}"
        super().save(*args, **kwargs)

    def __str__(self):
        return self.username

    @property
    def is_superadmin(self):
        return self.role == User.Role.SUPERADMIN

    def has_perm(self, perm, obj=None):
        return True

    def has_module_perms(self, app_label):
        return True