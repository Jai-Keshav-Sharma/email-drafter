from dataclasses import dataclass

from app.schemas import DraftResponse, FallbackReason
from app.tenant_config import TenantConfig


@dataclass(frozen=True)
class ResolvedDraft:
    """Final decision for one graph run, before storing and returning it."""

    failed: bool
    response: DraftResponse | None
    outcome: str
    error: str | None
    missing_placeholders: list[str]


def _fallback_response(
    run_id: str,
    action: str,
    message: str,
    reason: FallbackReason,
    missing: list[str],
) -> DraftResponse:
    return DraftResponse(
        run_id=run_id,
        action=action,
        mode="fallback",
        format="text",
        template_id=None,
        body=message,
        missing_placeholders=missing,
        fallback_reason=reason,
    )


def resolve_draft(
    config: TenantConfig, run_id: str, state: dict
) -> ResolvedDraft:
    """Turn graph state into a draft, fallback, no-action, or failure."""
    response_config = config.response
    fallback = response_config.fallback
    outcome = state.get("outcome") or "missing"
    template = state.get("template")
    result = state.get("result")
    missing = list(state.get("missing_placeholders") or [])
    error = state.get("error")

    if outcome == "ready":
        if result is None:
            return ResolvedDraft(
                failed=True,
                response=None,
                outcome=outcome,
                error=error or "Agent finished without a draft",
                missing_placeholders=missing,
            )
        if template is not None:
            response = DraftResponse(
                run_id=run_id,
                action=response_config.delivery,
                mode="template",
                format=template.format,
                template_id=template.template_id,
                body=result.body,
                missing_placeholders=[],
                fallback_reason=None,
            )
        else:
            response = DraftResponse(
                run_id=run_id,
                action=response_config.delivery,
                mode="free_form",
                format="text",
                template_id=None,
                body=result.body,
                missing_placeholders=[],
                fallback_reason=None,
            )
        return ResolvedDraft(
            failed=False,
            response=response,
            outcome=outcome,
            error=None,
            missing_placeholders=[],
        )

    if outcome == "no_match":
        if fallback is not None and fallback.on_no_match:
            return ResolvedDraft(
                failed=False,
                response=_fallback_response(
                    run_id,
                    response_config.delivery,
                    fallback.message,
                    "no_match",
                    [],
                ),
                outcome=outcome,
                error=None,
                missing_placeholders=[],
            )
        response = DraftResponse(
            run_id=run_id,
            action="none",
            mode="none",
            format="text",
            template_id=None,
            body=None,
            missing_placeholders=[],
            fallback_reason=None,
        )
        return ResolvedDraft(
            failed=False,
            response=response,
            outcome=outcome,
            error=None,
            missing_placeholders=[],
        )

    if outcome in ("unfilled_placeholders", "llm_error"):
        enabled = fallback is not None and (
            fallback.on_unfilled_template
            if outcome == "unfilled_placeholders"
            else fallback.on_llm_error
        )
        if enabled:
            reason: FallbackReason = outcome
            missing_for_fallback = (
                missing if outcome == "unfilled_placeholders" else []
            )
            return ResolvedDraft(
                failed=False,
                response=_fallback_response(
                    run_id,
                    response_config.delivery,
                    fallback.message,
                    reason,
                    missing_for_fallback,
                ),
                outcome=outcome,
                error=error,
                missing_placeholders=missing_for_fallback,
            )
        return ResolvedDraft(
            failed=True,
            response=None,
            outcome=outcome,
            error=error or outcome,
            missing_placeholders=missing,
        )

    return ResolvedDraft(
        failed=True,
        response=None,
        outcome=outcome,
        error=error or f"Unexpected graph outcome: {outcome!r}",
        missing_placeholders=missing,
    )
