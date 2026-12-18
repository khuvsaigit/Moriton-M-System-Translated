"""Advisory implementation of Moriton's inpatient priority questionnaire.

This module generates a recommendation and its reasons. It never confirms a
clinical priority or initiates treatment; an authorized veterinarian reviews it.
"""
from __future__ import annotations


PRIORITY_ORDER = {"P1": 1, "P2": 2, "P3": 3, "P4": 4}

DAILY_FIELDS = (
    "daily_treatment_notes", "current_clinical_condition", "treatment_changes",
    "changes_since_previous_assessment", "p1_p2_monitoring_confirmation",
    "response_to_treatment", "latest_observations_vital_signs", "surgery_procedure_details",
    "respiratory_status", "cardiovascular_status", "neurological_status", "mobility_status",
    "gastrointestinal_status", "infectious_isolation_status", "foal_pregnancy_postpartum_status",
    "continuous_treatment_monitoring_frequency", "next_treatment_scheduled_time",
    "surgery_diagnostics_scheduled_tomorrow", "repeat_tests", "pending_urgent_test_results",
    "duty_veterinarian_handover_notes", "discharge_readiness", "owner_update_contact_record",
    "treating_veterinarian_recommended_priority",
)

BOOLEAN_RULE_INPUTS = (
    "difficulty_breathing_or_oxygen", "cardiovascular_unstable", "cannot_stand_or_severe_neurological",
    "serious_infectious_isolation", "critical_or_premature_foal", "foal_bottle_feeding",
    "major_injury", "continuous_critical_treatment", "life_threatening_or_clinically_unstable",
    "major_emergency_surgery_within_five_days", "minor_or_scheduled_surgery",
    "high_risk_mare_or_postpartum_complication", "acute_colic_or_related_severe_condition",
    "hourly_treatment_or_observation", "treatment_every_two_to_four_hours",
    "urgent_test_result_may_change_treatment", "once_or_twice_daily_treatment",
    "surgery_tomorrow", "diagnostic_procedure_tomorrow", "stable_routine_inpatient",
    "stable_isolated_routine_treatment", "clinically_stable_awaiting_discharge",
    "sudden_fever", "sudden_temperature_change", "increased_respiratory_rate", "increased_heart_rate",
    "irregular_heart_rhythm", "reduced_appetite",
    "dehydration", "increased_discomfort", "reduced_movement", "clinically_stable",
)


def validate_assessment_payload(value: object) -> tuple[dict, dict]:
    if not isinstance(value, dict):
        raise ValueError("clinical_data must be an object")
    daily = value.get("daily_fields")
    rules = value.get("rule_inputs")
    if not isinstance(daily, dict) or not isinstance(rules, dict):
        raise ValueError("clinical_data must include daily_fields and rule_inputs objects")
    missing = [key for key in DAILY_FIELDS if key not in daily]
    if missing:
        raise ValueError("Complete every mandatory daily assessment field: " + ", ".join(missing))
    blank = [key for key in DAILY_FIELDS if daily[key] is None or
             (isinstance(daily[key], str) and not daily[key].strip()) or
             (isinstance(daily[key], (list, dict)) and not daily[key])]
    if blank:
        raise ValueError("Enter a value for each mandatory field; use N/A with a reason where it does not apply: " + ", ".join(blank))
    if not isinstance(daily["treating_veterinarian_recommended_priority"], str) or daily["treating_veterinarian_recommended_priority"] not in PRIORITY_ORDER:
        raise ValueError("treating_veterinarian_recommended_priority must be P1, P2, P3, or P4")
    if any(not isinstance(daily[key], str) for key in DAILY_FIELDS):
        raise ValueError("Every mandatory daily assessment field must be entered as text")
    invalid = [key for key in BOOLEAN_RULE_INPUTS if key in rules and type(rules[key]) is not bool]
    if invalid:
        raise ValueError("Rule inputs must be true or false: " + ", ".join(invalid))
    for key in ("respiratory_rate", "heart_rate", "temperature_c"):
        if key in rules and rules[key] not in (None, ""):
            if isinstance(rules[key], bool):
                raise ValueError(f"{key} must be numeric")
            try:
                numeric = float(rules[key])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} must be numeric") from exc
            if numeric < 0:
                raise ValueError(f"{key} cannot be negative")
            rules[key] = numeric
    mucous = rules.get("mucous_membranes")
    if mucous is not None and not isinstance(mucous, str):
        raise ValueError("mucous_membranes must be a string")
    if mucous not in (None, "", "normal", "pale", "red", "yellow", "other_abnormal"):
        raise ValueError("mucous_membranes must be normal, pale, red, yellow, or other_abnormal")
    return daily, rules


def recommend_priority(rules: dict) -> tuple[str, list[str]]:
    """Return a conservative advisory recommendation using explicit questionnaire rules."""
    p1, p2, p3, p4 = [], [], [], []
    for key, label in (
        ("difficulty_breathing_or_oxygen", "Breathing difficulty or oxygen need"),
        ("cardiovascular_unstable", "Unstable cardiovascular function"),
        ("cannot_stand_or_severe_neurological", "Cannot stand or severe neurological disorder"),
        ("serious_infectious_isolation", "Serious condition with infectious isolation"),
        ("critical_or_premature_foal", "Critically ill or premature foal"),
        ("foal_bottle_feeding", "Foal requiring bottle feeding"),
        ("major_injury", "Fracture, severe wound, or major injury"),
        ("continuous_critical_treatment", "Continuous critical treatment required"),
    ):
        if rules.get(key) is True:
            p1.append(label)

    vital_abnormalities = []
    if rules.get("respiratory_rate") not in (None, "") and rules["respiratory_rate"] >= 40:
        vital_abnormalities.append("Respiratory rate at or above 40")
    if rules.get("heart_rate") not in (None, "") and rules["heart_rate"] >= 60:
        vital_abnormalities.append("Heart rate at or above 60")
    if rules.get("temperature_c") not in (None, "") and rules["temperature_c"] >= 39:
        vital_abnormalities.append("Temperature at or above 39°C")
    if isinstance(rules.get("mucous_membranes"), str) and rules.get("mucous_membranes") in {"pale", "red", "yellow", "other_abnormal"}:
        vital_abnormalities.append("Abnormal mucous membrane appearance")
    # The questionnaire says a single abnormality must not by itself produce P1.
    # Two or more listed abnormalities are the smallest explicit combination available.
    if len(vital_abnormalities) >= 2:
        p1.extend(vital_abnormalities)

    for key, label in (
        ("life_threatening_or_clinically_unstable", "Life-threatening or clinically unstable (questionnaire maps this to P2)"),
        ("major_emergency_surgery_within_five_days", "Within five days after emergency or major surgery"),
        ("high_risk_mare_or_postpartum_complication", "High-risk mare or postpartum complication"),
        ("acute_colic_or_related_severe_condition", "Acute colic or related severe condition"),
        ("hourly_treatment_or_observation", "Hourly treatment or observation required"),
    ):
        if rules.get(key) is True:
            p2.append(label)

    symptom_groups = (
        (("sudden_fever", "sudden_temperature_change"), "temperature change/fever"),
        (("increased_respiratory_rate",), "increased respiratory rate"),
        (("increased_heart_rate", "irregular_heart_rhythm"), "cardiac-rate/rhythm change"),
        (("reduced_appetite",), "reduced appetite"), (("dehydration",), "dehydration"),
        (("increased_discomfort",), "increased discomfort"), (("reduced_movement",), "reduced movement"),
    )
    combined_symptoms = [label for keys, label in symptom_groups if any(rules.get(key) is True for key in keys)]
    if len(combined_symptoms) >= 2:
        p2.append("Combined deterioration symptoms: " + ", ".join(combined_symptoms))

    for key, label in (
        ("minor_or_scheduled_surgery", "Minor or scheduled surgery"),
        ("treatment_every_two_to_four_hours", "Treatment or observation every 2–4 hours"),
        ("urgent_test_result_may_change_treatment", "Urgent test result may change treatment"),
        ("stable_isolated_routine_treatment", "Stable isolation with routine treatment"),
    ):
        if rules.get(key) is True:
            p3.append(label)

    for key, label in (
        ("once_or_twice_daily_treatment", "Treatment once or twice daily"),
        ("surgery_tomorrow", "Surgery scheduled for tomorrow"),
        ("diagnostic_procedure_tomorrow", "Diagnostic procedure scheduled for tomorrow"),
        ("stable_routine_inpatient", "Stable inpatient receiving routine care"),
        ("clinically_stable_awaiting_discharge", "Clinically stable and awaiting discharge"),
    ):
        if rules.get(key) is True:
            p4.append(label)

    # The questionnaire says multiple P2s escalate to P1 and multiple P3s to P2.
    # Count distinct answered rules, not repeated observations, and require vet review.
    if len(p3) >= 2:
        p2.append("Multiple P3 conditions overlap")
    if len(p2) >= 2:
        p1.append("Multiple P2 conditions overlap")

    candidates = [("P1", p1), ("P2", p2), ("P3", p3), ("P4", p4)]
    for priority, reasons in candidates:
        if reasons:
            return priority, reasons + ["Advisory only: an authorized veterinarian must confirm the clinical priority."]
    return "P4", [
        "No higher-priority questionnaire trigger was selected; P4 is a provisional recommendation.",
        "Advisory only: an authorized veterinarian must confirm the clinical priority.",
    ]
