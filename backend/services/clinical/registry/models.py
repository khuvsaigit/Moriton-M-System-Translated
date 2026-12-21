import uuid
from django.core.exceptions import ValidationError
from django.db import models

class ScopedRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.UUIDField()
    version = models.PositiveIntegerField(default=1)
    class Meta:
        abstract = True

class Contact(ScopedRecord):
    display_name = models.CharField(max_length=200)
    normalized_phone = models.CharField(max_length=32, blank=True, db_index=True)
    email = models.EmailField(blank=True)


class BranchProfile(ScopedRecord):
    """Metadata for the current authorized branch; never grants branch access."""
    display_name = models.CharField(max_length=160)
    code = models.CharField(max_length=32)
    timezone_name = models.CharField(max_length=80, default="Asia/Ulaanbaatar")

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["organization_id", "branch_id"], name="branch_profile_scope_unique",
        )]

class Horse(ScopedRecord):
    name = models.CharField(max_length=160)
    breed = models.CharField(max_length=120, blank=True)
    tamga = models.CharField(max_length=120, blank=True)
    birth_year = models.PositiveSmallIntegerField(null=True, blank=True)
    age_precision = models.CharField(max_length=16, choices=[("exact", "Exact"), ("year", "Year"), ("approx", "Approximate"), ("unknown", "Unknown")], default="unknown")
    origin = models.CharField(max_length=200, blank=True)
    merged_into = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="merged_sources")
    class Meta:
        indexes = [models.Index(fields=["organization_id", "branch_id", "name"])]

class HorseIdentifier(ScopedRecord):
    horse = models.ForeignKey(Horse, on_delete=models.PROTECT, related_name="identifiers")
    identifier_type = models.CharField(max_length=40)
    issuer = models.CharField(max_length=100, blank=True)
    value = models.CharField(max_length=160)
    verified_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization_id", "branch_id", "identifier_type", "issuer", "value"], name="horse_identifier_scope_unique")]

class HorsePartyRole(ScopedRecord):
    horse = models.ForeignKey(Horse, on_delete=models.PROTECT, related_name="party_roles")
    contact = models.ForeignKey(Contact, on_delete=models.PROTECT, related_name="horse_roles")
    role = models.CharField(max_length=24, choices=[("owner", "Owner"), ("representative", "Representative"), ("payer", "Payer"), ("trainer", "Trainer")])
    valid_from = models.DateTimeField()
    valid_to = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(valid_to__isnull=True) | models.Q(valid_to__gt=models.F("valid_from")),
            name="horse_party_role_valid_window",
        )]

class ReceptionTask(ScopedRecord):
    class Status(models.TextChoices):
        NEW = "new", "New"
        ASSIGNED = "assigned", "Assigned"
        LINKED = "linked", "Linked"
        RESOLVED = "resolved", "Resolved"

    source = models.CharField(max_length=24, default="manual")
    source_request_id = models.CharField(max_length=120, blank=True)
    source_revision = models.CharField(max_length=64, blank=True)
    source_aggregate_version = models.PositiveIntegerField(default=0)
    source_time_local = models.CharField(max_length=80, blank=True)
    source_call_ids = models.JSONField(default=list, blank=True)
    category_labels = models.JSONField(default=list, blank=True)
    complaint = models.BooleanField(null=True, blank=True)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.NEW)
    customer_name = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    summary = models.TextField(blank=True)
    intake_details = models.JSONField(default=dict, blank=True)
    identity_status = models.CharField(max_length=24, default="unconfirmed")
    requested_at = models.DateTimeField(null=True, blank=True)
    assigned_to = models.UUIDField(null=True, blank=True)
    linked_horse = models.ForeignKey(Horse, null=True, blank=True, on_delete=models.PROTECT, related_name="reception_tasks")
    lead = models.ForeignKey("Lead", null=True, blank=True, on_delete=models.PROTECT, related_name="reception_tasks")
    visit = models.ForeignKey("Visit", null=True, blank=True, on_delete=models.PROTECT, related_name="reception_tasks")
    resolved_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization_id", "branch_id", "source", "source_request_id"], condition=~models.Q(source_request_id=""), name="reception_source_request_unique")]


class Lead(ScopedRecord):
    """Reception-owned customer journey, separate from each intake and appointment."""
    class RequestType(models.TextChoices):
        UNCLASSIFIED = "UNCLASSIFIED", "Unclassified"
        GENERAL_ENQUIRY = "GENERAL_ENQUIRY", "General enquiry"
        PRICE_ENQUIRY = "PRICE_ENQUIRY", "Price enquiry"
        ROUTINE_APPOINTMENT = "ROUTINE_APPOINTMENT", "Routine appointment"
        WALK_IN = "WALK_IN", "Walk-in"
        EMERGENCY = "EMERGENCY", "Emergency"
        FIELD_VISIT = "FIELD_VISIT", "Field visit"
        INPATIENT = "INPATIENT", "Potential inpatient admission"
        SURGERY_SPECIALIST = "SURGERY_SPECIALIST", "Surgery / specialist service enquiry"
    class Status(models.TextChoices):
        NEW = "NEW", "New"
        UNDER_REVIEW = "UNDER_REVIEW", "Under review"
        CONTACT_ATTEMPTED = "CONTACT_ATTEMPTED", "Contact attempted"
        CONTACTED = "CONTACTED", "Contacted"
        APPOINTMENT_REQUIRED = "APPOINTMENT_REQUIRED", "Appointment required"
        APPOINTMENT_BOOKED = "APPOINTMENT_BOOKED", "Appointment booked"
        ARRIVED = "ARRIVED", "Arrived / checked in"
        VISIT_COMPLETED = "VISIT_COMPLETED", "Visit completed"
        FOLLOW_UP_REQUIRED = "FOLLOW_UP_REQUIRED", "Follow-up required"
        FOLLOW_UP_BOOKED = "FOLLOW_UP_BOOKED", "Follow-up booked"
        CLOSED = "CLOSED", "Closed"
        ENQUIRY_ANSWERED = "ENQUIRY_ANSWERED", "Enquiry answered"
        UNABLE_TO_CONTACT = "UNABLE_TO_CONTACT", "Unable to contact"
        NOT_PROCEEDING = "NOT_PROCEEDING", "Customer not proceeding"
        REFERRED = "REFERRED", "Referred elsewhere"
        CANCELLED = "CANCELLED", "Appointment cancelled"
        NO_SHOW = "NO_SHOW", "No-show"
        EMERGENCY = "EMERGENCY", "Emergency escalated"
        INPATIENT = "INPATIENT", "Admitted as inpatient"

    source = models.CharField(max_length=32, default="manual")
    request_type = models.CharField(max_length=32, choices=RequestType.choices, default=RequestType.UNCLASSIFIED)
    status = models.CharField(max_length=32, choices=Status.choices, default=Status.NEW)
    contact_name = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=32, blank=True, db_index=True)
    requested_service = models.CharField(max_length=160, blank=True)
    summary = models.TextField(blank=True)
    requested_at = models.DateTimeField(null=True, blank=True)
    horse = models.ForeignKey(Horse, null=True, blank=True, on_delete=models.PROTECT, related_name="leads")
    assigned_to = models.UUIDField(null=True, blank=True)
    closure_reason = models.CharField(max_length=240, blank=True)
    class Meta:
        indexes = [models.Index(fields=["organization_id", "branch_id", "status", "created_at"], name="registry_lead_scope_status_idx")]


class LeadActivity(models.Model):
    """Append-only lead timeline, including contact attempts and status changes."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    lead = models.ForeignKey(Lead, on_delete=models.PROTECT, related_name="activities")
    actor_id = models.UUIDField(null=True, blank=True)
    kind = models.CharField(max_length=32)
    channel = models.CharField(max_length=32, blank=True)
    outcome = models.CharField(max_length=80, blank=True)
    notes = models.TextField(blank=True)
    next_action = models.CharField(max_length=240, blank=True)
    next_contact_at = models.DateTimeField(null=True, blank=True)
    from_status = models.CharField(max_length=32, blank=True)
    to_status = models.CharField(max_length=32, blank=True)
    details = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-occurred_at", "-id"]


class ReceptionTaskHistory(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    task = models.ForeignKey(ReceptionTask, on_delete=models.PROTECT, related_name="history")
    actor_id = models.UUIDField(null=True, blank=True)
    action = models.CharField(max_length=32)
    from_status = models.CharField(max_length=24, blank=True)
    to_status = models.CharField(max_length=24, blank=True)
    details = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField(auto_now_add=True)


class BranchVisitSequence(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField()
    branch_id = models.UUIDField()
    next_number = models.PositiveBigIntegerField(default=1)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization_id", "branch_id"], name="branch_visit_sequence_scope_unique")]


class Visit(ScopedRecord):
    class Status(models.TextChoices):
        REGISTERED = "REGISTERED", "Registered"
        ARRIVED = "ARRIVED", "Arrived"
        IN_PROGRESS = "IN_PROGRESS", "In progress"
        CLOSED = "CLOSED", "Closed"

    horse = models.ForeignKey(Horse, on_delete=models.PROTECT, related_name="visits")
    slip_number = models.CharField(max_length=32)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.REGISTERED)
    arrived_at = models.DateTimeField(null=True, blank=True)
    arrival_recorded_by = models.UUIDField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization_id", "branch_id", "slip_number"], name="visit_slip_number_scope_unique")]
        indexes = [models.Index(fields=["organization_id", "branch_id", "arrived_at"])]


class InpatientEpisode(ScopedRecord):
    """Branch-scoped inpatient stay; priority recommendations never replace vet decisions."""
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        DISCHARGED = "DISCHARGED", "Discharged"

    horse = models.ForeignKey(Horse, on_delete=models.PROTECT, related_name="inpatient_episodes")
    visit = models.ForeignKey(Visit, null=True, blank=True, on_delete=models.PROTECT, related_name="inpatient_episodes")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    admitted_at = models.DateTimeField()
    discharged_at = models.DateTimeField(null=True, blank=True)
    primary_practitioner_id = models.UUIDField(null=True, blank=True)
    location = models.CharField(max_length=120, blank=True)
    commercial_flags = models.JSONField(default=list, blank=True)
    stable_since = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization_id", "branch_id", "horse"],
            condition=models.Q(status="ACTIVE"), name="inpatient_active_horse_unique")]
        indexes = [models.Index(fields=["organization_id", "branch_id", "status", "admitted_at"], name="inpa_ep_scope_status")]


class InpatientAssessment(ScopedRecord):
    """Immutable snapshot of the mandatory daily clinical assessment and rule recommendation."""
    class Priority(models.TextChoices):
        P1 = "P1", "Critical"
        P2 = "P2", "Urgent"
        P3 = "P3", "Scheduled"
        P4 = "P4", "Routine"

    episode = models.ForeignKey(InpatientEpisode, on_delete=models.PROTECT, related_name="assessments")
    assessed_at = models.DateTimeField()
    assessment_date = models.DateField()
    clinical_data = models.JSONField(default=dict)
    recommended_priority = models.CharField(max_length=2, choices=Priority.choices)
    recommendation_reasons = models.JSONField(default=list, blank=True)
    review_required = models.BooleanField(default=True)
    rule_version = models.CharField(max_length=32, default="moriton-priority-v1")

    class Meta:
        indexes = [models.Index(fields=["organization_id", "branch_id", "episode", "assessed_at"], name="inpa_assess_scope_ep_date")]


class InpatientPriorityReview(ScopedRecord):
    """Append-only veterinary confirmation/override of one recommendation."""
    assessment = models.ForeignKey(InpatientAssessment, on_delete=models.PROTECT, related_name="reviews")
    priority = models.CharField(max_length=2, choices=InpatientAssessment.Priority.choices)
    reason = models.TextField(blank=True)
    reviewed_at = models.DateTimeField()
    reviewed_by = models.UUIDField()

    class Meta:
        indexes = [models.Index(fields=["organization_id", "branch_id", "assessment", "reviewed_at"], name="inpa_review_scope_assess")]


class InpatientPriorityList(ScopedRecord):
    """Versioned next-day list; incomplete assessments lock the version for review."""
    class Status(models.TextChoices):
        LOCKED = "LOCKED", "Locked: incomplete"
        PENDING_REVIEW = "PENDING_REVIEW", "Pending review"
        APPROVED = "APPROVED", "Approved"
        PUBLISHED = "PUBLISHED", "Published"

    service_date = models.DateField()
    assessment_date = models.DateField()
    revision = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.LOCKED)
    items = models.JSONField(default=list, blank=True)
    blockers = models.JSONField(default=list, blank=True)
    generated_at = models.DateTimeField()
    generated_by = models.UUIDField()
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.UUIDField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization_id", "branch_id", "service_date", "revision"],
            name="inpatient_priority_list_revision_unique")]
        indexes = [models.Index(fields=["organization_id", "branch_id", "service_date", "revision"],
            name="inpa_list_scope_date_rev")]


class VisitAssignment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    visit = models.ForeignKey(Visit, on_delete=models.PROTECT, related_name="assignments")
    practitioner_id = models.UUIDField()
    assigned_by = models.UUIDField()
    assigned_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=240, blank=True)


class ClinicalNote(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    visit = models.ForeignKey(Visit, on_delete=models.PROTECT, related_name="notes")
    note_type = models.CharField(max_length=32, default="general")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    version = models.PositiveIntegerField(default=1)
    created_by = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class ClinicalNoteRevision(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    note = models.ForeignKey(ClinicalNote, on_delete=models.PROTECT, related_name="revisions")
    revision = models.PositiveIntegerField()
    body = models.TextField()
    author_id = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["note", "revision"], name="clinical_note_revision_unique")]

class AuditEvent(models.Model):
    """Service-owned append-only evidence. Application code never updates/deletes rows."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    actor_id = models.UUIDField(null=True, blank=True)
    action = models.CharField(max_length=96)
    aggregate_type = models.CharField(max_length=64)
    aggregate_id = models.UUIDField()
    aggregate_version = models.PositiveIntegerField()
    correlation_id = models.UUIDField(db_index=True)
    causation_id = models.UUIDField(null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField(auto_now_add=True)

class OutboxEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    message_type = models.CharField(max_length=120)
    schema_version = models.PositiveSmallIntegerField(default=1)
    aggregate_id = models.UUIDField(db_index=True)
    aggregate_version = models.PositiveIntegerField()
    correlation_id = models.UUIDField(db_index=True)
    causation_id = models.UUIDField(null=True, blank=True)
    payload = models.JSONField()
    occurred_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)
    lease_token = models.UUIDField(null=True, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    attempt_count = models.PositiveIntegerField(default=0)
    class Meta:
        indexes = [models.Index(fields=["published_at", "lease_until", "occurred_at"])]

class InboxReceipt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(null=True, blank=True, db_index=True)
    branch_id = models.UUIDField(null=True, blank=True, db_index=True)
    producer = models.CharField(max_length=64)
    message_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    received_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["producer", "message_id"], name="clinical_inbox_message_unique")]

    def save(self, *args, **kwargs):
        if not self.organization_id or not self.branch_id:
            raise ValueError("inbox receipts require organization and branch scope")
        return super().save(*args, **kwargs)

class ServiceMembership(models.Model):
    """Snapshot used to revalidate local policy; identity provider remains external."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    actor_id = models.UUIDField(db_index=True)
    role = models.CharField(max_length=48)
    display_name = models.CharField(max_length=200, blank=True)
    permissions = models.JSONField(default=list)
    active = models.BooleanField(default=True)
    policy_version = models.PositiveIntegerField(default=1)
    valid_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization_id", "branch_id", "actor_id", "role"], name="membership_scope_actor_role_unique")]

class CognitoIdentityLink(models.Model):
    """Explicit link from a verified Cognito subject to one Moriton membership scope.

    This is an identity index, not an authorization source. Permissions are always
    loaded from the active ServiceMembership row for the linked scope.
    """
    issuer = models.CharField(max_length=255)
    subject = models.CharField(max_length=128)
    actor_id = models.UUIDField(db_index=True)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    role = models.CharField(max_length=48)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["issuer", "subject"], name="cognito_identity_issuer_subject_unique")]


class RegisteredDevice(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING"; ACTIVE = "ACTIVE"; REVOKED = "REVOKED"
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    actor_id = models.UUIDField(db_index=True)
    credential_id = models.CharField(max_length=1024, unique=True)
    public_key = models.TextField()
    relying_party_id = models.CharField(max_length=255, null=True, blank=True)
    origin = models.CharField(max_length=255, null=True, blank=True)
    sign_count = models.PositiveBigIntegerField(default=0)
    transports = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    enrolled_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.UUIDField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.CheckConstraint(
            condition=~models.Q(status="ACTIVE") | (
                models.Q(enrolled_at__isnull=False) & models.Q(approved_by__isnull=False) & models.Q(approved_at__isnull=False)
            ), name="active_device_requires_approval",
        )]

    def clean(self):
        if not self.relying_party_id or not self.origin:
            raise ValidationError("WebAuthn relying party and allowed origin must be configured")

class FieldAccessGrant(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization_id = models.UUIDField(db_index=True)
    branch_id = models.UUIDField(db_index=True)
    actor_id = models.UUIDField(db_index=True)
    device = models.ForeignKey(RegisteredDevice, on_delete=models.PROTECT)
    permission = models.CharField(max_length=96)
    valid_from = models.DateTimeField()
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    policy_version = models.PositiveIntegerField(default=1)
    created_by = models.UUIDField()
    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(expires_at__gt=models.F("valid_from")), name="field_grant_positive_window")]


class Practitioner(ScopedRecord):
    display_name = models.CharField(max_length=200)
    active = models.BooleanField(default=True)


class PractitionerQualification(ScopedRecord):
    created_by = models.UUIDField(null=True, blank=True)
    practitioner = models.ForeignKey(Practitioner, on_delete=models.PROTECT, related_name="qualifications")
    code = models.CharField(max_length=80)
    valid_from = models.DateTimeField()
    valid_until = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(valid_until__isnull=True) | models.Q(valid_until__gt=models.F("valid_from")),
            name="qualification_valid_window",
        )]


class PractitionerShift(ScopedRecord):
    created_by = models.UUIDField(null=True, blank=True)
    practitioner = models.ForeignKey(Practitioner, on_delete=models.PROTECT, related_name="shifts")
    kind = models.CharField(max_length=24, choices=[("CLINIC", "Clinic shift"), ("BREAK", "Break"), ("LEAVE", "Leave"), ("ON_CALL", "On-call"), ("FIELD_DUTY", "Field duty")], default="CLINIC")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=[("SCHEDULED", "Scheduled"), ("CANCELLED", "Cancelled")], default="SCHEDULED")
    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="practitioner_shift_positive_window")]
        indexes = [models.Index(fields=["organization_id", "branch_id", "starts_at", "ends_at"])]


class ScheduleResource(ScopedRecord):
    name = models.CharField(max_length=160)
    resource_type = models.CharField(max_length=40)
    active = models.BooleanField(default=True)


class AppointmentService(ScopedRecord):
    """Branch-owned booking rules; values are explicitly configured by authorized staff."""
    code = models.CharField(max_length=80)
    display_name = models.CharField(max_length=160)
    duration_minutes = models.PositiveSmallIntegerField(default=60)
    preparation_minutes = models.PositiveSmallIntegerField(default=0)
    recovery_minutes = models.PositiveSmallIntegerField(default=0)
    preparation_instructions = models.TextField(blank=True)
    qualification_codes = models.JSONField(default=list, blank=True)
    required_resource_type = models.CharField(max_length=40, blank=True)
    assignment_approval_required = models.BooleanField(default=False)
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization_id", "branch_id", "code"], name="appointment_service_scope_code_unique")]


class BranchWorkingHours(ScopedRecord):
    weekday = models.PositiveSmallIntegerField()  # Monday=0 ... Sunday=6
    opens_at = models.TimeField(null=True, blank=True)
    closes_at = models.TimeField(null=True, blank=True)
    closed = models.BooleanField(default=False)
    effective_from = models.DateField(null=True, blank=True)
    effective_until = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(weekday__gte=0, weekday__lte=6), name="branch_hours_weekday_range")]
        indexes = [models.Index(fields=["organization_id", "branch_id", "weekday", "effective_from"])]


class Appointment(ScopedRecord):
    class Status(models.TextChoices):
        REQUESTED = "REQUESTED", "Requested"
        CONFIRMED = "CONFIRMED", "Confirmed"
        ARRIVED = "ARRIVED", "Arrived"
        IN_PROGRESS = "IN_PROGRESS", "In progress"
        CANCELLED = "CANCELLED", "Cancelled"
        NO_SHOW = "NO_SHOW", "No-show"
        COMPLETED = "COMPLETED", "Completed"

    horse = models.ForeignKey(Horse, on_delete=models.PROTECT, related_name="appointments")
    request_key = models.CharField(max_length=120, blank=True)
    request_fingerprint = models.CharField(max_length=64, blank=True)
    conflict_warnings = models.JSONField(default=list, blank=True)
    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.PROTECT, related_name="appointments")
    visit = models.ForeignKey(Visit, null=True, blank=True, on_delete=models.PROTECT, related_name="appointments")
    practitioner = models.ForeignKey(Practitioner, null=True, blank=True, on_delete=models.PROTECT, related_name="appointments")
    resource = models.ForeignKey(ScheduleResource, null=True, blank=True, on_delete=models.PROTECT, related_name="appointments")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.REQUESTED)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.UUIDField(null=True, blank=True)
    arrived_at = models.DateTimeField(null=True, blank=True)
    arrival_recorded_by = models.UUIDField(null=True, blank=True)
    care_setting = models.CharField(max_length=32, default="CLINIC_OUTPATIENT")
    arrival_type = models.CharField(max_length=24, default="SCHEDULED")
    service_code = models.CharField(max_length=80, blank=True)
    service_codes = models.JSONField(default=list, blank=True)
    owner_name = models.CharField(max_length=200, blank=True)
    presenter_name = models.CharField(max_length=200, blank=True)
    referring_vet = models.CharField(max_length=200, blank=True)
    preparation_instructions = models.TextField(blank=True)
    supporting_staff_ids = models.JSONField(default=list, blank=True)
    reason = models.TextField(blank=True)
    urgency = models.CharField(max_length=24, default="ROUTINE")
    appointment_contact = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)
    cancellation_reason = models.CharField(max_length=1000, blank=True)
    cancellation_requester = models.CharField(max_length=200, blank=True)
    cancellation_outcome = models.CharField(max_length=32, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.UUIDField(null=True, blank=True)
    no_show_at = models.DateTimeField(null=True, blank=True)
    no_show_by = models.UUIDField(null=True, blank=True)
    completion_disposition = models.CharField(max_length=24, blank=True)
    completion_notes = models.TextField(blank=True)
    follow_up_due_at = models.DateTimeField(null=True, blank=True)
    follow_up_owner = models.UUIDField(null=True, blank=True)
    assignment_pending = models.BooleanField(default=False)
    assignment_reason = models.CharField(max_length=1000, blank=True)
    assignment_approved_by = models.UUIDField(null=True, blank=True)
    assignment_approved_at = models.DateTimeField(null=True, blank=True)
    calendly_reference = models.CharField(max_length=200, blank=True)
    sync_state = models.CharField(max_length=24, default="NOT_CONFIGURED")
    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="appointment_positive_window"),
            models.UniqueConstraint(fields=["organization_id", "branch_id", "request_key"],
                condition=~models.Q(request_key=""), name="appointment_request_key_unique"),
        ]
        indexes = [models.Index(fields=["organization_id", "branch_id", "starts_at", "status"])]


class ScreeningForm(ScopedRecord):
    name = models.CharField(max_length=160)
    active = models.BooleanField(default=True)


class ScreeningFormVersion(ScopedRecord):
    created_by = models.UUIDField(null=True, blank=True)
    form = models.ForeignKey(ScreeningForm, on_delete=models.PROTECT, related_name="versions")
    version = models.PositiveIntegerField()
    schema = models.JSONField(default=dict)
    published_at = models.DateTimeField(null=True, blank=True)
    published_by = models.UUIDField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["form", "version"], name="screening_form_version_unique")]


class ScreeningAnswer(ScopedRecord):
    created_by = models.UUIDField(null=True, blank=True)
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        SUBMITTED = "SUBMITTED", "Submitted"

    form_version = models.ForeignKey(ScreeningFormVersion, on_delete=models.PROTECT, related_name="answers")
    visit = models.ForeignKey(Visit, on_delete=models.PROTECT, related_name="screening_answers")
    revision = models.PositiveIntegerField(default=1)
    answers = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    submitted_by = models.UUIDField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["visit", "form_version", "revision"], name="screening_answer_revision_unique")]


class ScreeningReview(ScopedRecord):
    created_by = models.UUIDField(null=True, blank=True)
    class Decision(models.TextChoices):
        PENDING = "PENDING", "Pending review"
        CLEARED = "CLEARED", "Cleared"
        NOT_CLEARED = "NOT_CLEARED", "Not cleared"
        FOLLOW_UP = "FOLLOW_UP", "Follow-up required"

    answer = models.ForeignKey(ScreeningAnswer, on_delete=models.PROTECT, related_name="reviews")
    decision = models.CharField(max_length=16, choices=Decision.choices, default=Decision.PENDING)
    reviewer_id = models.UUIDField(null=True, blank=True)
    policy_version = models.CharField(max_length=64, blank=True)
    rationale = models.TextField(blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)


class Prescription(ScopedRecord):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Draft"
        VERIFIED = "VERIFIED", "Verified"
        CANCELLED = "CANCELLED", "Cancelled"
        COMPLETED = "COMPLETED", "Completed"

    visit = models.ForeignKey(Visit, on_delete=models.PROTECT, related_name="prescriptions")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    verified_by = models.UUIDField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)


class PrescriptionLine(ScopedRecord):
    prescription = models.ForeignKey(Prescription, on_delete=models.PROTECT, related_name="lines")
    medication_name = models.CharField(max_length=200)
    prescribed_quantity = models.DecimalField(max_digits=14, decimal_places=4)
    unit = models.CharField(max_length=32)
    instructions = models.TextField(blank=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(prescribed_quantity__gt=0), name="prescription_line_quantity_positive")]


class PhysicalMedicationIssue(ScopedRecord):
    """Immutable fact that a physical quantity was handed out; ERP posting is separate."""
    prescription_line = models.ForeignKey(PrescriptionLine, on_delete=models.PROTECT, related_name="physical_issues")
    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    unit = models.CharField(max_length=32)
    issued_at = models.DateTimeField()


class MedicationAdministration(ScopedRecord):
    """Clinical administration record. Creating one never creates a stock movement."""
    physical_issue = models.ForeignKey(PhysicalMedicationIssue, on_delete=models.PROTECT, related_name="administrations")
    dose_quantity = models.DecimalField(max_digits=14, decimal_places=4)
    unit = models.CharField(max_length=32)
    administered_at = models.DateTimeField()
    performer_id = models.UUIDField()
    outcome = models.CharField(max_length=24, default="GIVEN")
    note = models.TextField(blank=True)


class MedicationCorrectionIntent(ScopedRecord):
    class Kind(models.TextChoices):
        CANCEL = "CANCEL", "Cancel prescription"
        RELEASE = "RELEASE", "Release reservation"
        SUBSTITUTE = "SUBSTITUTE", "Substitute medication"
        RETURN = "RETURN", "Return medication"
        WASTE = "WASTE", "Record waste"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    prescription = models.ForeignKey(Prescription, on_delete=models.PROTECT, related_name="correction_intents")
    original_issue = models.ForeignKey(PhysicalMedicationIssue, null=True, blank=True, on_delete=models.PROTECT, related_name="correction_intents")
    quantity = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    unit = models.CharField(max_length=32, blank=True)
    reason = models.TextField()
    state = models.CharField(max_length=24, default="PENDING_POLICY")


class ChargeSource(ScopedRecord):
    """Stable local charge provenance; no invoice is created until billing policy is approved."""
    source_event_id = models.UUIDField()
    source_version = models.PositiveIntegerField(default=1)
    charge_type = models.CharField(max_length=40)
    quantity = models.DecimalField(max_digits=14, decimal_places=4)
    unit_price = models.DecimalField(max_digits=14, decimal_places=4)
    currency = models.CharField(max_length=3)
    invoice_line_ref = models.CharField(max_length=160, blank=True)
    billing_state = models.CharField(max_length=24, default="POLICY_PENDING")
    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization_id", "branch_id", "source_event_id", "source_version", "charge_type"], name="charge_source_identity_unique")]


class FinancialWorkflowState(ScopedRecord):
    class DepositState(models.TextChoices):
        UNVERIFIED = "UNVERIFIED", "Unverified"
        PENDING = "PENDING", "Pending"
        CONFIRMED = "CONFIRMED", "Confirmed"
        UNKNOWN = "UNKNOWN", "Unknown"
        RECONCILING = "RECONCILING", "Reconciling"
        MANUAL_REVIEW = "MANUAL_REVIEW", "Manual review"

    class ClearanceState(models.TextChoices):
        UNVERIFIED = "UNVERIFIED", "Unverified"
        DUE = "DUE", "Due"
        CLEARED = "CLEARED", "Cleared"
        EXCEPTION_APPROVED = "EXCEPTION_APPROVED", "Exception approved"

    visit = models.OneToOneField(Visit, on_delete=models.PROTECT, related_name="financial_workflow")
    estimate_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    deposit_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, blank=True)
    deposit_state = models.CharField(max_length=20, choices=DepositState.choices, default=DepositState.UNVERIFIED)
    clearance_state = models.CharField(max_length=24, choices=ClearanceState.choices, default=ClearanceState.UNVERIFIED)
    policy_version = models.CharField(max_length=64, blank=True)
