"""Evidence-backed value-investing findings submitted before the research debate."""

from collections.abc import Iterable
from math import fsum
from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

Method = Literal["buffett", "duan", "li-lu", "munger", "graham"]
VALUE_LENSES: tuple[str, ...] = get_args(Method)
Text = Annotated[str, Field(min_length=1)]
Number = Annotated[FiniteFloat, Field(strict=True)]
References = Annotated[list[Text], Field(min_length=1)]


class _ReviewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SourcedAmount(_ReviewModel):
    amount: Number
    evidence_ids: References


class SourcedRange(_ReviewModel):
    low: Number
    high: Number
    evidence_ids: References
    basis: Text | None = Field(default=None, description="How the source supports the bounds.")

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.low > self.high:
            raise ValueError("low must be less than or equal to high")
        return self


class OwnerEarnings(_ReviewModel):
    unit: Text = Field(description="Currency and scale shared by all inputs, e.g. USD millions.")
    period: Text = Field(description="Common reporting period of the inputs.")
    reported_earnings: SourcedAmount
    noncash_adjustments: SourcedAmount = Field(description="Net eligible add-backs.")
    maintenance_capex: SourcedRange = Field(description="Sustaining spending as a positive cost.")
    incremental_working_capital: SourcedRange = Field(
        description="Increment required to sustain operations. A release has a negative sign."
    )

    def components(self) -> tuple[tuple[str, SourcedAmount | SourcedRange], ...]:
        return (
            ("Reported earnings", self.reported_earnings),
            ("Net noncash adjustments", self.noncash_adjustments),
            ("Sustaining capital expenditure", self.maintenance_capex),
            ("Incremental working capital", self.incremental_working_capital),
        )

    @property
    def earnings_range(self) -> tuple[float, float]:
        amounts = (self.reported_earnings.amount, self.noncash_adjustments.amount)
        return (
            fsum((*amounts, -self.maintenance_capex.high, -self.incremental_working_capital.high)),
            fsum((*amounts, -self.maintenance_capex.low, -self.incremental_working_capital.low)),
        )

    @model_validator(mode="after")
    def check_bridge(self) -> Self:
        if self.maintenance_capex.low < 0:
            raise ValueError("maintenance_capex must be nonnegative")
        try:
            _ = self.earnings_range
        except OverflowError as exc:
            raise ValueError("owner earnings exceed the supported numeric range") from exc
        return self


class ValueFinding(_ReviewModel):
    method: Method
    status: Literal["assessed", "insufficient_evidence", "not_applicable"]
    claim: Text = Field(
        description="Finding, specific evidence gap, or reason for inapplicability."
    )
    evidence_ids: list[Text]
    counterargument: Text = Field(
        description="Counterargument or condition invalidating the claim."
    )
    next_observation: Text = Field(description="Evidence that would change the conclusion.")
    horizon: Text | None = None
    owner_earnings: OwnerEarnings | None = None

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        if self.status == "assessed" and not self.evidence_ids:
            raise ValueError("an assessed finding requires evidence_ids")
        if self.owner_earnings and (self.method != "buffett" or self.status != "assessed"):
            raise ValueError("owner_earnings requires an assessed buffett finding")
        return self


class ValueReview(_ReviewModel):
    """One finding per selected method, including methods with insufficient evidence."""

    findings: Annotated[list[ValueFinding], Field(min_length=1)]

    def cited_ids(self) -> set[str]:
        """Collect every cited source, including sources attached only to a bridge input."""
        cited: set[str] = set()
        for finding in self.findings:
            cited.update(finding.evidence_ids)
            if bridge := finding.owner_earnings:
                for _, component in bridge.components():
                    cited.update(component.evidence_ids)
        return cited


def validate_review(
    review: ValueReview, lenses: Iterable[str], evidence_ids: Iterable[str]
) -> None:
    """Check the submission against the methods and evidence actually available in this run."""
    selected = tuple(lenses)
    if sorted(f.method for f in review.findings) != sorted(set(selected)):
        raise ValueError(f"expected one finding for each selected method: {', '.join(selected)}")
    unknown = review.cited_ids().difference(evidence_ids)
    if unknown:
        raise ValueError(f"unknown evidence IDs: {', '.join(sorted(unknown))}")


def _render_bridge(bridge: OwnerEarnings) -> list[str]:
    low, high = bridge.earnings_range
    rows = [f"**Owner earnings** {low:,.12g} to {high:,.12g} {bridge.unit} ({bridge.period})", ""]
    for name, amount in bridge.components():
        if isinstance(amount, SourcedAmount):
            value = f"{amount.amount:,.12g}"
        else:
            value = f"{amount.low:,.12g} to {amount.high:,.12g}"
            if amount.basis:
                value += f" ({amount.basis})"
        rows.append(f"- {name} {value} [{', '.join(amount.evidence_ids)}]")
    return rows


def render_value_review(review: ValueReview) -> str:
    """Render accepted findings for downstream prompts and the research report."""
    names = {
        "buffett": "Warren Buffett",
        "duan": "Duan Yongping",
        "li-lu": "Li Lu",
        "munger": "Charlie Munger",
        "graham": "Benjamin Graham",
    }
    sections = []
    for finding in review.findings:
        lines = [
            f"#### {names[finding.method]} · {finding.status.replace('_', ' ')}",
            "",
            finding.claim,
        ]
        if finding.horizon:
            lines.extend(["", f"**Horizon** {finding.horizon}"])
        if finding.evidence_ids:
            lines.extend(["", f"**Evidence** {', '.join(finding.evidence_ids)}"])
        lines.extend(
            [
                "",
                f"**Counterargument or invalidation** {finding.counterargument}",
                "",
                f"**Next observation** {finding.next_observation}",
            ]
        )
        if finding.owner_earnings:
            lines.extend(["", *_render_bridge(finding.owner_earnings)])
        sections.append("\n".join(lines))
    return "\n\n".join(sections)
