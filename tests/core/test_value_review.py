import pytest
from pydantic import ValidationError

from ta_skills.value_review import VALUE_LENSES, ValueReview, render_value_review, validate_review


def finding(method="buffett", status="assessed", **overrides):
    return {
        "method": method,
        "status": status,
        "claim": "The purchase accounting treatment changed reported profit.",
        "evidence_ids": ["letter"],
        "counterargument": "Sustaining expenditure might exceed the estimate.",
        "next_observation": "Compare spending and unit volumes in the next filing.",
        **overrides,
    }


def earnings_bridge():
    return {
        "unit": "USD millions",
        "period": "FY1986",
        "reported_earnings": {"amount": 28.6, "evidence_ids": ["letter"]},
        "noncash_adjustments": {"amount": 19.9, "evidence_ids": ["letter"]},
        "maintenance_capex": {
            "low": 8.3,
            "high": 8.3,
            "evidence_ids": ["appendix"],
            "basis": "Management estimate",
        },
        "incremental_working_capital": {"low": 0, "high": 0, "evidence_ids": ["appendix"]},
    }


def test_scott_fetzer_bridge_and_rendering():
    bridge = earnings_bridge()
    old_bridge = {
        **bridge,
        "reported_earnings": {"amount": 40.2, "evidence_ids": ["letter"]},
        "noncash_adjustments": {"amount": 8.3, "evidence_ids": ["letter"]},
    }
    for version in [bridge, old_bridge]:
        review = ValueReview.model_validate({"findings": [finding(owner_earnings=version)]})
        validate_review(review, ["buffett"], ["letter", "appendix"])
        assert review.findings[0].owner_earnings.earnings_range == pytest.approx((40.2, 40.2))
        rendered = render_value_review(review)
        assert "40.2 to 40.2 USD millions (FY1986)" in rendered
        assert "Management estimate" in rendered
        assert "[appendix]" in rendered


def test_range_uses_cost_extremes_and_signed_working_capital():
    bridge = earnings_bridge()
    bridge["maintenance_capex"].update(low=7, high=9)
    bridge["incremental_working_capital"].update(low=-1, high=3)
    review = ValueReview.model_validate({"findings": [finding(owner_earnings=bridge)]})
    assert review.findings[0].owner_earnings.earnings_range == pytest.approx((36.5, 42.5))


def test_methods_and_abstentions_survive_round_trip():
    assert VALUE_LENSES == ("buffett", "duan", "li-lu", "munger", "graham")
    statuses = ["assessed", "insufficient_evidence", "not_applicable", "assessed", "assessed"]
    findings = [
        finding(method, status, evidence_ids=["letter"] if status == "assessed" else [])
        for method, status in zip(VALUE_LENSES, statuses, strict=True)
    ]
    review = ValueReview.model_validate({"findings": findings})
    validate_review(review, reversed(VALUE_LENSES), ["letter"])
    assert ValueReview.model_validate_json(review.model_dump_json()) == review
    rendered = render_value_review(review)
    assert "Duan Yongping · insufficient evidence" in rendered
    assert "Li Lu · not applicable" in rendered


@pytest.mark.parametrize("methods", [["buffett"], ["buffett", "buffett"], ["duan", "munger"]])
def test_method_coverage_must_match_run(methods):
    review = ValueReview.model_validate({"findings": [finding(method) for method in methods]})
    with pytest.raises(ValueError, match="one finding for each selected method"):
        validate_review(review, ["buffett", "duan"], ["letter"])


def test_reference_check_includes_abstentions_and_individual_bridge_components():
    bridge = earnings_bridge()
    bridge["reported_earnings"]["evidence_ids"] = ["income statement"]
    bridge["noncash_adjustments"]["evidence_ids"] = ["adjustment note"]
    bridge["incremental_working_capital"]["evidence_ids"] = ["funding note", "appendix"]
    review = ValueReview.model_validate(
        {
            "findings": [
                finding(owner_earnings=bridge),
                finding("duan", "insufficient_evidence", evidence_ids=["unsigned"]),
            ]
        }
    )
    assert review.cited_ids() == {
        "letter",
        "appendix",
        "income statement",
        "adjustment note",
        "funding note",
        "unsigned",
    }
    with pytest.raises(ValueError, match="unknown evidence IDs: appendix, unsigned"):
        validate_review(
            review,
            ["buffett", "duan"],
            ["letter", "income statement", "adjustment note", "funding note"],
        )


@pytest.mark.parametrize(
    ("component", "fields"),
    [
        ("maintenance_capex", {"low": 10, "high": 9}),
        ("maintenance_capex", {"low": -1}),
        ("incremental_working_capital", {"high": float("inf")}),
        ("reported_earnings", {"amount": float("nan")}),
        ("reported_earnings", {"amount": True}),
        ("noncash_adjustments", {"evidence_ids": []}),
        ("noncash_adjustments", {"evidence_ids": ["  "]}),
    ],
)
def test_invalid_bridge_inputs(component, fields):
    bridge = earnings_bridge()
    bridge[component].update(fields)
    with pytest.raises(ValidationError):
        ValueReview.model_validate({"findings": [finding(owner_earnings=bridge)]})


def test_rejects_overflow_and_agent_provided_output_ranges():
    bridge = earnings_bridge()
    bridge["reported_earnings"]["amount"] = bridge["noncash_adjustments"]["amount"] = 1e308
    with pytest.raises(ValidationError, match="supported numeric range"):
        ValueReview.model_validate({"findings": [finding(owner_earnings=bridge)]})
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ValueReview.model_validate(
            {"findings": [finding(owner_earnings={**earnings_bridge(), "earnings_range": [0, 1]})]}
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"evidence_ids": []},
        {"claim": "  "},
        {"method": "graham", "owner_earnings": earnings_bridge()},
        {"status": "insufficient_evidence", "owner_earnings": earnings_bridge()},
        {"method": "unknown"},
    ],
)
def test_invalid_finding(overrides):
    with pytest.raises(ValidationError):
        ValueReview.model_validate({"findings": [finding(**overrides)]})
