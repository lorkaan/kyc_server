from datetime import timedelta

from django.db import models, transaction
from django.db.models import Q
from encrypt.models import REPRESENTATION_HANDLERS, EncryptionType, EncryptionValue
from kyc.data_types import AnswerTypeEnum
from globalparams.models import GlobalParameter
from watchdog.generate_signals import create_signal
from utils.type_utils import isInteger, isString
from party.models import Party, PartyType
import pghistory
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.utils import timezone
from django.core.exceptions import ValidationError


from base.models import BaseModel
from users.models import User

# Create your models here.
"""
Constants designed to be global for controlling the KYC process via admin without
direct interference from the programmer
"""
@pghistory.track()
class KycRuleConstant(models.Model):
    """
    System-wide constants usable in conditions.
    """

    class ValueType(models.TextChoices):
        INT = "int", "Integer"
        FLOAT = "float", "Float"
        STRING = "string", "String"
        DATE = "date", "Date"
        BOOL = "bool", "Boolean"

    key = models.SlugField(unique=True)

    name = models.CharField(max_length=100)

    description = models.TextField(blank=True)

    value_type = models.CharField(
        max_length=20,
        choices=ValueType.choices
    )

    value_int = models.IntegerField(null=True, blank=True)
    value_float = models.FloatField(null=True, blank=True)
    value_string = models.CharField(max_length=255, null=True, blank=True)
    value_bool = models.BooleanField(null=True, blank=True)
    value_date = models.DateField(null=True, blank=True)

    is_active = models.BooleanField(default=True)

    updated_at = models.DateTimeField(default=timezone.now)

    def get_value(self):

        if self.value_type == self.ValueType.INT:
            return self.value_int

        if self.value_type == self.ValueType.FLOAT:
            return self.value_float

        if self.value_type == self.ValueType.STRING:
            return self.value_string

        if self.value_type == self.ValueType.BOOL:
            return self.value_bool

        if self.value_type == self.ValueType.DATE:
            return self.value_date

        return None

    def clean(self):

        fields = {
            "int": self.value_int,
            "float": self.value_float,
            "string": self.value_string,
            "bool": self.value_bool,
            "date": self.value_date,
        }

        filled = [v for v in fields.values() if v is not None]

        if len(filled) != 1:
            raise ValidationError(
                "Exactly one value field must be populated"
            )

    def __str__(self):
        return self.key

class RelationshipRole(models.Model):
    """
    Reference table for allowed roles in a Person–Company relationship
    """
    code = models.CharField(max_length=50, unique=True)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    is_ownership_role = models.BooleanField(default=False)

    class Meta:
        db_table = "relationship_role"

    def __str__(self):
        return self.name

class KYCStatus(models.Model):
    """
    Reference table for KYC lifecycle statuses
    """
    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=50)

    is_terminal = models.BooleanField(default=False)
    requires_review = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "kyc_status"

    def __str__(self):
        return self.name

_default_risk_score = {
    'H': 8,
    'M': 6,
    'L': 3
}

_risk_score_global_param_prefix = "risk_score_"

class RiskScore(BaseModel):

    class RiskCategory(models.TextChoices):
        HIGH = 'H', "High"
        MEDIUM = 'M', "Medium"
        LOW = 'L', "Low"

    kyc_record = models.ForeignKey(
        "KYCRecord",
        on_delete=models.CASCADE,
        related_name="risk_scores",
        null=True,
        blank=True
    )

    score = models.IntegerField()

    label = models.CharField(max_length=1, choices=RiskCategory.choices, default=RiskCategory.HIGH)

    # Added a created by User to ensure that Risk Scores are validated by user
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, related_name="risk_scores_created")

    doc_path = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    @classmethod
    def get_score_for_category(cls, score_catergory):
        from globalparams.models import GlobalParameter
        if isinstance(score_catergory, cls.RiskCategory):
            default_score = _default_risk_score.get(score_catergory.value, 10)
            global_param_key = f"{_risk_score_global_param_prefix}{score_catergory.label.lower()}"
            try:
                global_param = GlobalParameter.objects.get(name=global_param_key)
                global_val = global_param.get_value()
                if isInteger(global_val) and global_val >= 0:
                    return global_val
                else:
                    return default_score
            except GlobalParameter.DoesNotExist:
                return default_score
            except Exception as e:
                #import logging
                #logger = logging.getLogger()
                #logger.error(e)
                return default_score
        else:
            raise TypeError(f"Expected a RiskCategory, but got: {type(score_catergory)} --> {score_catergory}")

    @classmethod   
    def get_category_for_score(cls, score: int):
        high = cls.get_score_for_category(cls.RiskCategory.HIGH)
        medium = cls.get_score_for_category(cls.RiskCategory.MEDIUM)

        if score >= high:
            return cls.RiskCategory.HIGH
        elif score >= medium:
            return cls.RiskCategory.MEDIUM
        return cls.RiskCategory.LOW
    
    def normalize(self):
        if not isString(self.doc_path):
            self.doc_path = None
        if (not isInteger(self.score) or self.score < 0) and not isinstance(self.label, self.__class__.RiskCategory):
            # sensible default
            raise ValidationError(f"Got Invalid score {type(self.score)} --> {self.score} and invalid label {type(self.label)} --> {self.label}")
        elif not isinstance(self.label, self.__class__.RiskCategory):
            self.label = self.get_category_for_score(self.score)
        elif not isInteger(self.score) or self.score < 0:
            self.score = self.__class__.get_score_for_category(self.label)
        else:
            # Both score and label given
            temp_category = self.get_category_for_score(self.score)
            if temp_category != self.label:
                self.label = temp_category

    def clean(self):
        self.normalize()
        super().clean()

    def save(self, *args, **kwargs):
        self.normalize()
        super().save(*args, **kwargs)

    def full_clean(self, *args, **kwargs):
        self.normalize()
        return super().full_clean(*args, **kwargs)

    @classmethod
    def create(cls, kyc_record=None, score=None, label=None, doc_path=None):
        if label is not None and not isinstance(label, cls.RiskCategory):
            try:
                label = cls.RiskCategory(label)  # 🔥 converts "M" → RiskCategory.MEDIUM
            except ValueError:
                raise ValidationError(f"Invalid label: {label}")

        obj = cls(
            kyc_record=kyc_record,
            score=score,
            label=label,
            doc_path=doc_path
        )

        obj.full_clean()
        obj.save()
        return obj
        
_default_kyc_expiry_time_in_days = 365 * 2
_kyc_expiry_global_key = "kyc_expiry"

@pghistory.track()
class KYCRecord(BaseModel):

    _document_expiry_question_code = "documents_id_date_expiry"

    class VerificationType(models.TextChoices):
        MANUAL = 'M', "Manual"
        SYSTEM = 'S', "System"
        NOT_SET = "N", "Not Set"

    status = models.ForeignKey(
        "KYCStatus",
        on_delete=models.PROTECT,
        related_name="kyc_records",
    )
    party = models.ForeignKey(
        Party, on_delete=models.CASCADE, related_name="kyc_records",
        null=True,
        blank=True
    )

    notes = models.TextField(blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, related_name="verified_kyc_records")

    expiry_date = models.DateField(null=True, blank=True)

    is_current = models.BooleanField(default=False)

    verification_type = models.CharField(
        max_length=1,
        choices=VerificationType.choices,
        default=VerificationType.NOT_SET
    )

    submitted_by = models.ForeignKey(User, on_delete=models.PROTECT, null=True, blank=True, related_name="submitted_kyc_records")

    @property
    def risk_score(self):
        return self.risk_scores.order_by("-created_at").first()
    
    def verify_manual(self, user):
        if not isinstance(user, User):
            raise ValidationError("Manual verification requires a valid user")

        self.verification_type = self.VerificationType.MANUAL
        self.verified_by = user
        self.verified_at = timezone.now()

        self.full_clean()
        self.save()


    def verify_system(self):
        self.verification_type = self.VerificationType.SYSTEM
        self.verified_by = None
        self.verified_at = timezone.now()

        self.full_clean()
        self.save()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["party"],
                condition=Q(is_current=True),
                name="one_current_kyc_per_party"
            )
        ]
        ordering = ["-created_at"]

    @classmethod
    def get_days_til_expiry_from_global(cls):
        try:
            query = GlobalParameter.objects.get(name=_kyc_expiry_global_key)
            num_in_days = query.get_value()
            if isInteger(num_in_days, lambda x: x > 0):
                return num_in_days
            else:
                return _default_kyc_expiry_time_in_days
        except GlobalParameter.DoesNotExist:
            return _default_kyc_expiry_time_in_days
        except Exception:
            return _default_kyc_expiry_time_in_days

    def clean(self):
        existing_current = (
            KYCRecord.objects
            .filter(party=self.party, is_current=True)
            .exclude(pk=self.pk)
            .exists()
        )
        if existing_current and not self.is_current:
            raise ValidationError(
                "A current KYC record already exists for this party. "
                "You must explicitly set is_current=True to replace it."
            )
        
        vt = self.verification_type

        if vt == self.VerificationType.NOT_SET:
            if self.verified_at is not None or self.verified_by is not None:
                raise ValidationError(
                    "NOT_SET verification must not have verified_at or verified_by."
                )

        elif vt == self.VerificationType.MANUAL:
            if self.verified_at is None:
                raise ValidationError("Manual verification requires verified_at.")
            if self.verified_by is None:
                raise ValidationError("Manual verification requires verified_by.")

        elif vt == self.VerificationType.SYSTEM:
            if self.verified_at is None:
                raise ValidationError("System verification requires verified_at.")
            if self.verified_by is not None:
                raise ValidationError("System verification must not have verified_by.")

    def save(self, *args, **kwargs):
        with transaction.atomic():
            is_new_verification = False

            if self.pk:
                old = self.__class__.objects.filter(pk=self.pk).only("verified_at").first()
                if old and old.verified_at is None and self.verified_at is not None:
                    is_new_verification = True
            else:
                # brand new object
                if self.verified_at is not None:
                    is_new_verification = True

            if is_new_verification:
                days_til_expiry = self.__class__.get_days_til_expiry_from_global()
                doc_expiry_date_answer = KycAnswer.objects.filter(kyc_record=self, question__key=self.__class__._document_expiry_question_code).first()
                expiry_date_set_flag = False
                if isinstance(doc_expiry_date_answer, KycAnswer):
                    doc_expiry = doc_expiry_date_answer.value_date
                    if doc_expiry != None and doc_expiry >= self.verified_at.date() and (doc_expiry - self.verified_at.date()).days < days_til_expiry:
                        self.expiry_date = doc_expiry
                        expiry_date_set_flag = True

                if not expiry_date_set_flag:
                    self.expiry_date = (self.verified_at + timedelta(days=days_til_expiry)).date()

            super().save(*args, **kwargs)

            if is_new_verification:
                create_signal(instance=self, signal_type_label="create_expiry_event")

            if self.verified_at is not None:

                latest_verified = (
                    KYCRecord.objects
                    .filter(party=self.party, verified_at__isnull=False)
                    .order_by("-verified_at")
                    .first()
                )

                if latest_verified:
                    # Set correct current
                    KYCRecord.objects.filter(
                        party=self.party
                    ).exclude(pk=latest_verified.pk).update(is_current=False)

                    if not latest_verified.is_current:
                        latest_verified.is_current = True
                        super(KYCRecord, latest_verified).save(update_fields=["is_current"])

@pghistory.track()
class KycQuestionGroup(models.Model):
    key = models.SlugField(unique=True)
    label = models.CharField(max_length=255)
    order = models.PositiveIntegerField(default=0)
    description = models.TextField(null=True, blank=True)
    required = models.BooleanField(default=True)
    is_repeatable = models.BooleanField(default=False)  # NEW: repeatable group
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.label

    def save(self, *args, **kwargs):
        if self.description is not None:
            self.description = self.description.strip() or None

        super().save(*args, **kwargs)

@pghistory.track()
class ReferenceSet(models.Model):
    """
    Master reference list (countries, titles, etc.)
    """
    key = models.SlugField(unique=True)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)

    is_active = models.BooleanField(default=True)
    version = models.PositiveIntegerField(default=1)

    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return self.name
    
@pghistory.track()
class ReferenceValue(models.Model):
    """
    Values inside a reference set
    """
    reference_set = models.ForeignKey(
        ReferenceSet,
        on_delete=models.CASCADE,
        related_name="values"
    )

    code = models.CharField(max_length=20)   # e.g. US, CA, MR
    label = models.CharField(max_length=255) # United States
    order = models.PositiveIntegerField(default=0)

    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ("reference_set", "code")
        ordering = ["order"]

    def __str__(self):
        return f"{self.label} ({self.code})"

@pghistory.track()
class KycQuestion(models.Model):

    key = models.SlugField(unique=True, max_length=255)
    label = models.CharField(max_length=500)

    party_type = models.ForeignKey(
        PartyType,
        on_delete=models.PROTECT,
        related_name="kyc_questions",
        null=True,
        blank=True
    )

    group = models.ForeignKey(
        KycQuestionGroup,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="questions"
    )

    reference_set = models.ForeignKey(
        ReferenceSet,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="questions"
    )

    answer_type = models.CharField(max_length=1, choices=AnswerTypeEnum)
    required = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    requires_document = models.BooleanField(default=False)
    is_repeatable = models.BooleanField(default=False)  # NEW: repeatable question
    encrypt_type = models.ForeignKey(EncryptionType, on_delete=models.CASCADE, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.label
    
    def is_effectively_required(self, kyc_record):
        """
        Returns whether this question is required
        for a given KYC record, considering conditions.
        """

        # Base rule
        if not self.required:
            return False

        # Active REQUIRE conditions
        conditions = self.conditions.filter(
            is_active=True,
            condition_type=KycCondition.ConditionType.REQUIRE
        ).order_by("priority")

        # No overrides → base applies
        if not conditions.exists():
            return True

        # All conditions must pass
        for cond in conditions:
            if not cond.evaluate(kyc_record):
                return False

        return True
    
    def is_visible(self, kyc_record):
        conditions = self.conditions.filter(
            is_active=True,
            condition_type=KycCondition.ConditionType.SHOW
        )

        if not conditions.exists():
            return True

        return all(
            c.evaluate(kyc_record) for c in conditions
        )
        
    def clean(self):
        super().clean()

        # Choice questions must use reference sets
        if self.answer_type in {
            AnswerTypeEnum.SINGLE,
            AnswerTypeEnum.MULTI,
        }:
            if not self.reference_set:
                raise ValidationError(
                    "Single/Multi choice questions must have a reference set."
                )

        # Non-choice questions must NOT have reference sets
        if self.answer_type not in {
            AnswerTypeEnum.SINGLE,
            AnswerTypeEnum.MULTI,
        }:
            if self.reference_set:
                raise ValidationError(
                    "Only Single/Multi questions may use reference sets."
                )
        # -------------------------------
        # Enforce encryption whitelist
        # -------------------------------
        if self.encrypt_type != None and self.answer_type not in REPRESENTATION_HANDLERS.keys():
            raise ValidationError(
                {"answer_type": f"Answer type '{self.answer_type}' is not allowed for encryption."}
            )
            
@pghistory.track()
class KycCondition(models.Model):
    """
    A rule controlling visibility / requirement / validation of a question.
    """

    class ConditionType(models.TextChoices):
        SHOW = "S", "Show question"
        REQUIRE = "R", "Require answer"
        BLOCK = "B", "Block submission"
        VALIDATE = "V", "Custom validation"

    target_question = models.ForeignKey(
        KycQuestion,
        on_delete=models.CASCADE,
        related_name="conditions"
    )

    condition_type = models.CharField(
        max_length=1,
        choices=ConditionType.choices
    )

    # BooleanLogicEngine-compatible JSON
    rule = models.JSONField()

    description = models.TextField(blank=True)

    is_active = models.BooleanField(default=True)

    priority = models.PositiveIntegerField(default=0)

    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["priority", "id"]

    def __str__(self):
        return f"{self.target_question.key} [{self.condition_type}]"

@pghistory.track()
class KycConditionDependency(models.Model):
    """
    Declares which questions a condition depends on.
    """

    condition = models.ForeignKey(
        KycCondition,
        on_delete=models.CASCADE,
        related_name="dependencies"
    )

    source_question = models.ForeignKey(
        KycQuestion,
        on_delete=models.CASCADE,
        related_name="dependent_conditions"
    )

    # If dependency is inside a repeatable group
    group = models.ForeignKey(
        KycQuestionGroup,
        null=True,
        blank=True,
        on_delete=models.CASCADE
    )

    is_required = models.BooleanField(
        default=True,
        help_text="If false, missing value does not invalidate rule"
    )

    class Meta:
        unique_together = (
            "condition",
            "source_question",
            "group",
        )

    def __str__(self):
        return f"{self.condition} <- {self.source_question.key}"

phone_validator = RegexValidator(
    regex=r'^\+?\d{9,15}$',
    message="Phone number must be entered in the format: '+999999999'. Up to 15 digits allowed."
)

@pghistory.track()
class KycAnswer(models.Model):

    kyc_record = models.ForeignKey(
        KYCRecord,
        on_delete=models.CASCADE,
        related_name="answers"
    )

    question = models.ForeignKey(
        KycQuestion,
        on_delete=models.CASCADE,
        related_name="answers"
    )

    repeat_index = models.PositiveIntegerField(default=0)

    # -----------------------
    # Scalar values
    # -----------------------

    value_number = models.DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True
    )

    value_text = models.TextField(null=True, blank=True)

    value_bool = models.BooleanField(null=True, blank=True)

    value_reference = models.ForeignKey(
        ReferenceValue,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="single_answers"
    )

    value_date = models.DateField(null=True, blank=True)

    value_date_from = models.DateField(null=True, blank=True)
    value_date_to = models.DateField(null=True, blank=True)

    value_email = models.EmailField(null=True, blank=True)

    value_phone = models.CharField(
        max_length=16,
        null=True,
        blank=True,
        validators=[phone_validator],
        help_text="Enter phone number in international format"
    )

    value_encrypt = models.ForeignKey(EncryptionValue, on_delete=models.CASCADE, null=True, blank=True)

    value_filename = models.CharField(
        max_length=500,
        null=True,
        blank=True,
        help_text="Please Enter File Path"
    )

    # -----------------------

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["kyc_record", "question", "repeat_index"],
                name="unique_answer_instance"
            )
        ]

    # -------------------------------------------------
    # Value detection
    # -------------------------------------------------

    def has_value(self):

        has_multi = self.pk and self.selected_options.exists()

        has_range = (
            self.value_date_from is not None and
            self.value_date_to is not None
        )

        return any([
            self.value_number is not None,
            bool(self.value_text),
            self.value_bool is not None,
            self.value_reference is not None,
            self.value_date is not None,
            has_range,
            has_multi,
            bool(self.value_email),
            bool(self.value_phone),
            bool(self.value_filename)
        ])

    # -------------------------------------------------
    # Validation
    # -------------------------------------------------

    def clean(self):

        super().clean()

        question = self.question
        t = question.answer_type

        # -----------------------
        # Repeat handling
        # -----------------------

        if self.repeat_index != 0 and not question.is_repeatable and not question.group.is_repeatable:
            raise ValidationError(
                f"The question: '{question.label}' does not allow multiple answers\n{question.pk}\t{question.key}"
            )

        # -----------------------
        # Attachments
        # -----------------------

        if question.requires_document:
            if not self.pk or not self.attachments.exists():
                raise ValidationError(
                    f"Supporting document required for question: '{question.label}'\n{question.pk}\t{question.key}"
                )

        # -----------------------
        # Value existence
        # -----------------------

        has_multi = self.pk and self.selected_options.exists()
        has_value = self.has_value()

        if not question.required and not has_value:
            return

        if question.required and not has_value:
            raise ValidationError(
                f"The question '{question.label}' requires an answer.{question.pk}\t{question.key}"
            )

        # -----------------------
        # Type validation
        # -----------------------

        if t == AnswerTypeEnum.NUMBER:
            if self.value_number is None:
                raise ValidationError(f"Question '{question.label}: Number answer required\n{question.pk}\t{question.key}")

        elif t == AnswerTypeEnum.TEXT or t == AnswerTypeEnum.TEXT_AREA:
            if not self.value_text:
                raise ValidationError(f"Question '{question.label}': Text answer required\n{question.pk}\t{question.key}")

        elif t == AnswerTypeEnum.BOOL:
            if self.value_bool is None:
                raise ValidationError(f"Question: '{question.label}': Boolean answer required\n{question.pk}\t{question.key}")

        # -----------------------
        # SINGLE
        # -----------------------

        elif t == AnswerTypeEnum.SINGLE:

            if self.value_reference is None:
                raise ValidationError(
                    f"Question: '{question.label}': Exactly one option must be selected\n{question.pk}\t{question.key}"
                )

            if has_multi:
                raise ValidationError(
                    f"Question: '{question.label}': Single choice cannot have multiple options\n{question.pk}\t{question.key}"
                )

            # Validate reference set
            if question.reference_set:
                if self.value_reference.reference_set_id != question.reference_set_id:
                    raise ValidationError(
                        f"Question: '{question.label}': Invalid reference value selected\n{question.pk}\t{question.key}"
                    )

        # -----------------------
        # MULTI
        # -----------------------

        elif t == AnswerTypeEnum.MULTI: # This needs to change for when required becomes true

            if self.value_reference is not None:
                raise ValidationError(
                    f"Question: '{question.label}': Multi choice cannot use single reference\n{question.pk}\t{question.key}"
                )

            if question.required and not has_multi:
                raise ValidationError(
                    f"Question: '{question.label}': At least one option must be selected\n{question.pk}\t{question.key}"
                )

            # Validate all selections
            if question.reference_set:
                invalid = self.selected_options.exclude(
                    reference_value__reference_set=question.reference_set
                ).exists()

                if invalid:
                    raise ValidationError(
                        f"Question: '{question.label}': One or more selected options are invalid\n{question.pk}\t{question.key}"
                    )

        # -----------------------
        # DATE
        # -----------------------

        elif t == AnswerTypeEnum.DATE:

            if self.value_date is None:
                raise ValidationError(f"Question: '{question.label}': Date required\n{question.pk}\t{question.key}")

        # -----------------------
        # RANGE
        # -----------------------

        elif t == AnswerTypeEnum.RANGE:

            if not self.value_date_from or not self.value_date_to:
                raise ValidationError(f"Question: '{question.label}': Date range required\n{question.pk}\t{question.key}")

            if self.value_date_from > self.value_date_to:
                raise ValidationError(
                    f"Question: '{question.label}': Start date must be before end date\n{question.pk}\t{question.key}"
                )

        # -----------------------
        # PHONE
        # -----------------------

        elif t == AnswerTypeEnum.PHONE:

            if not self.value_phone:
                raise ValidationError(f"Question: '{question.label}': Phone number required\n{question.pk}\t{question.key}")

        # -----------------------
        # EMAIL
        # -----------------------

        elif t == AnswerTypeEnum.EMAIL:

            if not self.value_email:
                raise ValidationError(f"Question: '{question.label}': Email address required\n{question.pk}\t{question.key}")

        # -------------------------------------------------
        # Group-level validation
        # -------------------------------------------------
        """
        if question.group_id:

            group = (
                KycQuestionGroup.objects
                .prefetch_related("questions")
                .get(pk=question.group_id)
            )

            answers = (
                KycAnswer.objects
                .filter(
                    kyc_record=self.kyc_record,
                    repeat_index=self.repeat_index,
                    question__group=group
                )
                .select_related("question")
            )

            answer_map = {
                a.question_id: a
                for a in answers
            }

            for q in group.questions.all():

                ans = answer_map.get(q.id)

                if q.required and (not ans or not ans.has_value()):
                    raise ValidationError(
                        f"Required question '{q.label}' "
                        f"is missing in repeat {self.repeat_index}"
                    )
        """


# =====================================================
# MULTI SELECT TABLE
# =====================================================

@pghistory.track()
class KycAnswerOption(models.Model):

    answer = models.ForeignKey(
        KycAnswer,
        on_delete=models.CASCADE,
        related_name="selected_options"
    )

    reference_value = models.ForeignKey(
        ReferenceValue,
        on_delete=models.PROTECT,
        related_name="multi_answers",
        null=True,   # temporary
    )

    created_at = models.DateTimeField(default=timezone.now)

    class Meta:

        unique_together = ("answer", "reference_value")

        indexes = [
            models.Index(fields=["answer"]),
            models.Index(fields=["reference_value"]),
        ]

    def __str__(self):
        return f"{self.answer_id} → {self.reference_value.code}"

"""
Validation for a file
"""
def validate_file(file):

    max_size = 10 * 1024 * 1024  # 10MB

    if file.size > max_size:
        raise ValidationError("File too large (max 10MB)")

    allowed = [
        "application/pdf",
        "image/jpeg",
        "image/png"
    ]

    if file.content_type not in allowed:
        raise ValidationError("Unsupported file type")

@pghistory.track()
class KycAnswerAttachment(BaseModel):

    answer = models.ForeignKey(
        KycAnswer,
        on_delete=models.CASCADE,
        related_name="attachments"
    )

    file = models.FileField(
        upload_to="kyc/answers/%Y/%m/%d/",
        validators=[validate_file]
    )

    original_name = models.CharField(max_length=255)

    content_type = models.CharField(max_length=100)

    size = models.BigIntegerField()

    uploaded_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL
    )

    description = models.TextField(blank=True)

    class Meta:
        ordering = ["created_at", "updated_at"]

    def __str__(self):
        return self.original_name