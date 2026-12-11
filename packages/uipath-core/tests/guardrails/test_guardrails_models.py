"""Tests for guardrails models normalization validators."""

from typing import TYPE_CHECKING

from uipath.core.guardrails import (
    AllFieldsSelector,
    FieldReference,
    FieldSource,
    GuardrailValidationErrorType,
    GuardrailValidationResult,
    GuardrailValidationResultType,
)

if TYPE_CHECKING:
    pass


class TestGuardrailsModelsNormalization:
    """Test guardrails models field normalization."""

    def test_field_reference_normalizes_capitalized_source(
        self,
    ) -> None:
        """Test that FieldReference normalizes capitalized source values to lowercase."""
        # Create FieldReference with capitalized "Input" - should normalize to FieldSource.INPUT
        field_ref = FieldReference(path="testField", source="Input")  # type: ignore[arg-type]
        assert field_ref.source == FieldSource.INPUT

        # Create FieldReference with capitalized "Output" - should normalize to FieldSource.OUTPUT
        field_ref = FieldReference(path="testField", source="Output")  # type: ignore[arg-type]
        assert field_ref.source == FieldSource.OUTPUT

        # Create FieldReference with lowercase "input" - should work as-is
        field_ref = FieldReference(path="testField", source="input")  # type: ignore[arg-type]
        assert field_ref.source == FieldSource.INPUT

    def test_all_fields_selector_normalizes_capitalized_sources(
        self,
    ) -> None:
        """Test that AllFieldsSelector normalizes capitalized source values in the list."""
        # Create AllFieldsSelector with capitalized "Input" and "Output" - should normalize
        selector = AllFieldsSelector(
            selector_type="all",
            sources=["Input", "Output"],  # type: ignore[list-item]
        )
        assert FieldSource.INPUT in selector.sources
        assert FieldSource.OUTPUT in selector.sources
        assert len(selector.sources) == 2

        # Create AllFieldsSelector with mixed case - should normalize all
        selector = AllFieldsSelector(
            selector_type="all",
            sources=["Input", "output"],  # type: ignore[list-item]
        )
        assert FieldSource.INPUT in selector.sources
        assert FieldSource.OUTPUT in selector.sources


class TestGuardrailValidationResultFlaggedAttachmentIds:
    """Test GuardrailValidationResult.flagged_attachment_ids."""

    def test_defaults_to_none(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.PASSED, reason=""
        )
        assert result.flagged_attachment_ids is None

    def test_populates_from_alias(self) -> None:
        result = GuardrailValidationResult.model_validate(
            {
                "result": "validation_failed",
                "reason": "PII detected",
                "flaggedAttachmentIds": ["a", "b"],
            }
        )
        assert result.flagged_attachment_ids == ["a", "b"]

    def test_populates_from_field_name(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.VALIDATION_FAILED,
            reason="PII detected",
            flagged_attachment_ids=["a"],
        )
        assert result.flagged_attachment_ids == ["a"]

    def test_dumps_by_alias_like_span_id(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.VALIDATION_FAILED,
            reason="PII detected",
            span_id="span",
            flagged_attachment_ids=["a"],
        )
        dumped = result.model_dump(by_alias=True)
        assert dumped["spanId"] == "span"
        assert dumped["flaggedAttachmentIds"] == ["a"]

    def test_dumps_none_by_alias_like_span_id(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.PASSED, reason=""
        )
        dumped = result.model_dump(by_alias=True)
        assert dumped["spanId"] is None
        assert dumped["flaggedAttachmentIds"] is None
        assert "flaggedAttachmentIds" not in result.model_dump(
            by_alias=True, exclude_none=True
        )


class TestGuardrailValidationResultErrorType:
    """Test GuardrailValidationResult.error_type."""

    def test_enum_values(self) -> None:
        assert GuardrailValidationErrorType.PROVIDER_ERROR.value == "provider_error"
        assert GuardrailValidationErrorType.INTERNAL_ERROR.value == "internal_error"
        assert (
            GuardrailValidationErrorType.RATE_LIMIT_EXCEEDED.value
            == "rate_limit_exceeded"
        )

    def test_defaults_to_none(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.VALIDATION_FAILED, reason=""
        )
        assert result.error_type is None

    def test_populates_from_alias(self) -> None:
        result = GuardrailValidationResult.model_validate(
            {
                "result": "validation_failed",
                "reason": "Judge model rejected the request",
                "errorType": "provider_error",
            }
        )
        assert result.result == GuardrailValidationResultType.VALIDATION_FAILED
        assert result.error_type == GuardrailValidationErrorType.PROVIDER_ERROR

    def test_populates_from_field_name(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.VALIDATION_FAILED,
            reason="",
            error_type=GuardrailValidationErrorType.RATE_LIMIT_EXCEEDED,
        )
        assert result.error_type == GuardrailValidationErrorType.RATE_LIMIT_EXCEEDED

    def test_round_trips_by_alias(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.VALIDATION_FAILED,
            reason="",
            error_type=GuardrailValidationErrorType.INTERNAL_ERROR,
        )
        dumped = result.model_dump(by_alias=True)
        assert dumped["errorType"] == GuardrailValidationErrorType.INTERNAL_ERROR
        assert GuardrailValidationResult.model_validate(dumped) == result

    def test_dumps_none_by_alias(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.PASSED, reason=""
        )
        assert result.model_dump(by_alias=True)["errorType"] is None
        assert "errorType" not in result.model_dump(by_alias=True, exclude_none=True)


class TestGuardrailValidationResultInspectedAttachments:
    """Test inspected_attachment_ids and not_evaluated_reason."""

    def test_default_to_none(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.PASSED, reason=""
        )
        assert result.inspected_attachment_ids is None
        assert result.not_evaluated_reason is None

    def test_populate_from_alias(self) -> None:
        result = GuardrailValidationResult.model_validate(
            {
                "result": "passed",
                "reason": "Not evaluated",
                "inspectedAttachmentIds": [],
                "notEvaluatedReason": "noReadableFileContent",
            }
        )
        assert result.inspected_attachment_ids == []
        assert result.not_evaluated_reason == "noReadableFileContent"

    def test_populate_from_field_name(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.VALIDATION_FAILED,
            reason="PII detected",
            flagged_attachment_ids=["a"],
            inspected_attachment_ids=["a", "b"],
            not_evaluated_reason="fileContentRejected",
        )
        assert result.flagged_attachment_ids == ["a"]
        assert result.inspected_attachment_ids == ["a", "b"]
        assert result.not_evaluated_reason == "fileContentRejected"

    def test_empty_list_stays_distinct_from_none(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.PASSED,
            reason="",
            inspected_attachment_ids=[],
        )
        assert result.inspected_attachment_ids == []
        assert result.inspected_attachment_ids is not None

    def test_round_trip_by_alias(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.PASSED,
            reason="",
            inspected_attachment_ids=["a"],
            not_evaluated_reason="fileContentTooShort",
        )
        dumped = result.model_dump(by_alias=True)
        assert dumped["inspectedAttachmentIds"] == ["a"]
        assert dumped["notEvaluatedReason"] == "fileContentTooShort"
        assert GuardrailValidationResult.model_validate(dumped) == result

    def test_dump_none_by_alias(self) -> None:
        result = GuardrailValidationResult(
            result=GuardrailValidationResultType.PASSED, reason=""
        )
        dumped = result.model_dump(by_alias=True)
        assert dumped["inspectedAttachmentIds"] is None
        assert dumped["notEvaluatedReason"] is None
        excluded = result.model_dump(by_alias=True, exclude_none=True)
        assert "inspectedAttachmentIds" not in excluded
        assert "notEvaluatedReason" not in excluded
