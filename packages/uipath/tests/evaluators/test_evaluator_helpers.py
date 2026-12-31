"""Test module for evaluator helper functions.

This module contains comprehensive tests for helper functions used by coded evaluators,
including functions for tool call extraction (`extract_tool_calls`, `extract_tool_calls_names`,
`extract_tool_calls_outputs`) and various scoring functions (`tool_calls_args_score`,
`tool_calls_count_score`, `tool_calls_order_score`, `tool_calls_output_score`).
These tests ensure consistent behavior and proper justification structures for each helper.
"""

from itertools import permutations
from typing import Any

import pytest

from uipath.eval._helpers.evaluators_helpers import (
    _calls_match,
    _match_key,
    _sanitize_tool_name,
    extract_tool_calls,
    extract_tool_calls_names,
    extract_tool_calls_outputs,
    tool_calls_args_score,
    tool_calls_count_score,
    tool_calls_order_score,
    tool_calls_output_score,
    trace_to_str,
)
from uipath.eval.models.models import ToolCall, ToolOutput


class TestToolCallsOrderScore:
    """Test tool_calls_order_score helper function."""

    def test_empty_both_lists(self) -> None:
        """Test when both expected and actual lists are empty."""
        score, justification = tool_calls_order_score([], [], strict=False)

        assert score == 1.0
        assert isinstance(justification, dict)
        assert "actual" in justification
        assert "expected" in justification
        assert "lcs" in justification
        assert justification["lcs"] == []

    def test_empty_actual_list(self) -> None:
        """Test when actual list is empty but expected is not."""
        score, justification = tool_calls_order_score([], ["tool1"], strict=False)

        assert score == 0.0
        assert isinstance(justification, dict)
        assert justification["actual"] == str([])
        assert justification["expected"] == str(["tool1"])
        assert justification["lcs"] == []

    def test_empty_expected_list(self) -> None:
        """Test when expected list is empty but actual is not."""
        score, justification = tool_calls_order_score(["tool1"], [], strict=False)

        assert score == 0.0
        assert isinstance(justification, dict)
        assert justification["actual"] == str(["tool1"])
        assert justification["expected"] == str([])
        assert justification["lcs"] == []

    def test_perfect_match_non_strict(self) -> None:
        """Test perfect match in non-strict mode."""
        actual = ["tool1", "tool2", "tool3"]
        expected = ["tool1", "tool2", "tool3"]
        score, justification = tool_calls_order_score(actual, expected, strict=False)

        assert score == 1.0
        assert justification["lcs"] == expected
        assert justification["actual"] == str(actual)
        assert justification["expected"] == str(expected)

    def test_perfect_match_strict(self) -> None:
        """Test perfect match in strict mode."""
        actual = ["tool1", "tool2", "tool3"]
        expected = ["tool1", "tool2", "tool3"]
        score, justification = tool_calls_order_score(actual, expected, strict=True)

        assert score == 1.0
        assert justification["lcs"] == expected

    def test_partial_match_non_strict(self) -> None:
        """Test partial match in non-strict mode (LCS calculation)."""
        actual = ["tool1", "tool3", "tool2"]
        expected = ["tool1", "tool2", "tool3"]
        score, justification = tool_calls_order_score(actual, expected, strict=False)

        # LCS should be calculated - score should be between 0 and 1
        assert 0.0 < score < 1.0
        assert len(justification["lcs"]) > 0

    def test_mismatch_strict(self) -> None:
        """Test mismatch in strict mode."""
        actual = ["tool2", "tool1"]
        expected = ["tool1", "tool2"]
        score, justification = tool_calls_order_score(actual, expected, strict=True)

        assert score == 0.0
        assert justification["lcs"] == []


class TestToolCallsCountScore:
    """Test tool_calls_count_score helper function."""

    @pytest.mark.parametrize("strict", [False, True])
    def test_zero_expected_count_allows_other_tools(self, strict: bool) -> None:
        """A zero scheduling count does not prohibit calendar lookups."""
        score, justification = tool_calls_count_score(
            {"calendar_lookup": 1}, {"schedule": ("=", 0)}, strict=strict
        )

        assert score == 1.0
        assert (
            "Actual: 0, Expected: 0, Score: 1.0"
            == justification["explained_tool_calls_count"]["schedule"]
        )

    @pytest.mark.parametrize("strict", [False, True])
    @pytest.mark.parametrize(
        ("comparator", "count", "expected_score"),
        [
            ("=", 0, 1.0),
            ("==", 0, 1.0),
            ("<=", 1, 1.0),
            ("<", 1, 1.0),
            (">=", 0, 1.0),
            ("!=", 1, 1.0),
            ("=", 1, 0.0),
            (">", 0, 0.0),
        ],
    )
    def test_empty_actual_counts_use_comparator(
        self, strict: bool, comparator: str, count: int, expected_score: float
    ) -> None:
        """Absent tool calls must be compared as zero calls."""
        score, justification = tool_calls_count_score(
            {}, {"schedule": (comparator, count)}, strict=strict
        )

        assert score == expected_score
        assert "Actual: 0" in justification["explained_tool_calls_count"]["schedule"]

    @pytest.mark.parametrize(("strict", "expected_score"), [(False, 0.5), (True, 0.0)])
    def test_empty_actual_counts_mixed_expectations(
        self, strict: bool, expected_score: float
    ) -> None:
        """An empty trace can satisfy some, but not all, count criteria."""
        score, justification = tool_calls_count_score(
            {}, {"schedule": ("=", 0), "lookup": ("=", 1)}, strict=strict
        )

        assert score == expected_score
        assert "Score: 0.0" in justification["explained_tool_calls_count"]["lookup"]

    def test_empty_both_dicts(self) -> None:
        """Test when both expected and actual dicts are empty."""
        score, justification = tool_calls_count_score({}, {}, strict=False)

        assert score == 1.0
        assert isinstance(justification, dict)
        assert "explained_tool_calls_count" in justification
        assert isinstance(justification["explained_tool_calls_count"], dict)
        assert "_result" in justification["explained_tool_calls_count"]

    def test_empty_actual_dict(self) -> None:
        """Test when actual dict is empty but expected is not."""
        expected = {"tool1": ("==", 1)}
        score, justification = tool_calls_count_score({}, expected, strict=False)

        assert score == 0.0
        assert isinstance(justification["explained_tool_calls_count"], dict)
        assert (
            "Actual: 0, Expected: 1, Score: 0.0"
            == justification["explained_tool_calls_count"]["tool1"]
        )

    def test_empty_expected_dict(self) -> None:
        """Test when expected dict is empty but actual is not."""
        actual = {"tool1": 1}
        score, justification = tool_calls_count_score(actual, {}, strict=False)

        assert score == 0.0
        assert isinstance(justification["explained_tool_calls_count"], dict)
        assert "_result" in justification["explained_tool_calls_count"]

    def test_perfect_match_non_strict(self) -> None:
        """Test perfect match in non-strict mode."""
        actual = {"tool1": 2, "tool2": 1}
        expected = {"tool1": ("==", 2), "tool2": ("==", 1)}
        score, justification = tool_calls_count_score(actual, expected, strict=False)

        assert score == 1.0
        assert "tool1" in justification["explained_tool_calls_count"]
        assert "tool2" in justification["explained_tool_calls_count"]
        assert "Score: 1.0" in justification["explained_tool_calls_count"]["tool1"]
        assert "Score: 1.0" in justification["explained_tool_calls_count"]["tool2"]

    def test_partial_match_non_strict(self) -> None:
        """Test partial match in non-strict mode."""
        actual = {"tool1": 2, "tool2": 0}
        expected = {"tool1": ("==", 2), "tool2": ("==", 1)}
        score, justification = tool_calls_count_score(actual, expected, strict=False)

        assert score == 0.5  # 1 out of 2 matches
        assert "Score: 1.0" in justification["explained_tool_calls_count"]["tool1"]
        assert "Score: 0.0" in justification["explained_tool_calls_count"]["tool2"]

    def test_mismatch_strict(self) -> None:
        """Test mismatch in strict mode (early return)."""
        actual = {"tool1": 2, "tool2": 0}
        expected = {"tool1": ("==", 2), "tool2": ("==", 1)}
        score, justification = tool_calls_count_score(actual, expected, strict=True)

        # Should return 0 and only include the failing tool
        assert score == 0.0
        assert len(justification["explained_tool_calls_count"]) == 1
        assert "tool2" in justification["explained_tool_calls_count"]

    def test_comparator_operations(self) -> None:
        """Test different comparator operations."""
        actual = {"tool1": 5}

        # Test greater than
        expected_gt = {"tool1": (">", 3)}
        score, justification = tool_calls_count_score(actual, expected_gt, strict=False)
        assert score == 1.0

        # Test less than or equal
        expected_le = {"tool1": ("<=", 5)}
        score, justification = tool_calls_count_score(actual, expected_le, strict=False)
        assert score == 1.0

        # Test not equal
        expected_ne = {"tool1": ("!=", 3)}
        score, justification = tool_calls_count_score(actual, expected_ne, strict=False)
        assert score == 1.0


class TestToolCallsArgsScore:
    """Test tool_calls_args_score helper function."""

    def test_empty_both_lists(self) -> None:
        """Test when both expected and actual lists are empty."""
        score, justification = tool_calls_args_score([], [], strict=False)

        assert score == 1.0
        assert isinstance(justification, dict)
        assert "explained_tool_calls_args" in justification
        assert isinstance(justification["explained_tool_calls_args"], dict)
        assert "_result" in justification["explained_tool_calls_args"]

    def test_empty_actual_list(self) -> None:
        """Test when actual list is empty but expected is not."""
        expected = [ToolCall(name="tool1", args={"arg": "val"})]
        score, justification = tool_calls_args_score([], expected, strict=False)

        assert score == 0.0
        assert isinstance(justification["explained_tool_calls_args"], dict)
        assert "_result" in justification["explained_tool_calls_args"]

    def test_empty_expected_list(self) -> None:
        """Test when expected list is empty but actual is not."""
        actual = [ToolCall(name="tool1", args={"arg": "val"})]
        score, justification = tool_calls_args_score(actual, [], strict=False)

        assert score == 0.0
        assert isinstance(justification["explained_tool_calls_args"], dict)
        assert "_result" in justification["explained_tool_calls_args"]

    def test_perfect_match_exact_mode(self) -> None:
        """Test perfect match in exact mode (default)."""
        actual = [ToolCall(name="tool1", args={"arg1": "val1", "arg2": "val2"})]
        expected = [ToolCall(name="tool1", args={"arg1": "val1", "arg2": "val2"})]
        score, justification = tool_calls_args_score(
            actual, expected, strict=False, subset=False
        )

        assert score == 1.0
        assert "tool1_0" in justification["explained_tool_calls_args"]
        assert "Score: 1.0" in justification["explained_tool_calls_args"]["tool1_0"]

    def test_perfect_match_subset_mode(self) -> None:
        """Test perfect match in subset mode."""
        actual = [
            ToolCall(
                name="tool1", args={"arg1": "val1", "arg2": "val2", "extra": "val"}
            )
        ]
        expected = [ToolCall(name="tool1", args={"arg1": "val1", "arg2": "val2"})]
        score, justification = tool_calls_args_score(
            actual, expected, strict=False, subset=True
        )

        assert score == 1.0
        assert "Score: 1.0" in justification["explained_tool_calls_args"]["tool1_0"]

    @pytest.mark.parametrize("strict", [False, True])
    @pytest.mark.parametrize("order", list(permutations(range(3))))
    def test_subset_score_does_not_depend_on_the_order_of_the_expected_calls(
        self, order: tuple[int, ...], strict: bool
    ) -> None:
        """A loose expectation leaves a call for the stricter one that needs it."""
        actual = [
            ToolCall(name="tool", args=args)
            for args in ({"x": 1, "y": 2, "z": 3}, {"x": 1, "y": 2}, {"x": 1})
        ]
        score, justification = tool_calls_args_score(
            actual, [actual[i] for i in order], strict=strict, subset=True
        )

        assert score == 1.0
        assert len(justification["explained_tool_calls_args"]) == 3

    @pytest.mark.parametrize(
        "expected_count, score", [(1100, 1.0), (1200, 1100 / 1200)]
    )
    def test_many_identical_calls_are_matched(
        self, expected_count: int, score: float
    ) -> None:
        """The match does not recurse once per call."""
        call = ToolCall(name="tool", args={"x": 1})

        assert tool_calls_args_score([call] * 1100, [call] * expected_count)[
            0
        ] == pytest.approx(score)

    def test_mismatch_exact_mode(self) -> None:
        """Test mismatch in exact mode."""
        actual = [ToolCall(name="tool1", args={"arg1": "val1"})]
        expected = [ToolCall(name="tool1", args={"arg1": "val1", "arg2": "val2"})]
        score, justification = tool_calls_args_score(
            actual, expected, strict=False, subset=False
        )

        assert score == 0.0
        assert "Score: 0.0" in justification["explained_tool_calls_args"]["tool1_0"]

    def test_multiple_tool_calls(self) -> None:
        """Test with multiple tool calls."""
        actual = [
            ToolCall(name="tool1", args={"arg1": "val1"}),
            ToolCall(name="tool2", args={"arg2": "val2"}),
        ]
        expected = [
            ToolCall(name="tool1", args={"arg1": "val1"}),
            ToolCall(name="tool2", args={"arg2": "val2"}),
        ]
        score, justification = tool_calls_args_score(actual, expected, strict=False)

        assert score == 1.0
        assert len(justification["explained_tool_calls_args"]) == 2
        assert "tool1_0" in justification["explained_tool_calls_args"]
        assert "tool2_0" in justification["explained_tool_calls_args"]

    def test_strict_mode_with_mismatch(self) -> None:
        """Test strict mode with partial matches."""
        actual = [
            ToolCall(name="tool1", args={"arg1": "val1"}),
            ToolCall(name="tool2", args={"arg2": "wrong"}),
        ]
        expected = [
            ToolCall(name="tool1", args={"arg1": "val1"}),
            ToolCall(name="tool2", args={"arg2": "val2"}),
        ]
        score, justification = tool_calls_args_score(actual, expected, strict=True)

        # In strict mode, partial match should still score proportionally unless all match
        assert score == 0.0  # strict mode requires all to match


class TestToolCallsOutputScore:
    """Test tool_calls_output_score helper function."""

    def test_empty_both_lists(self) -> None:
        """Test when both expected and actual lists are empty."""
        score, justification = tool_calls_output_score([], [], strict=False)

        assert score == 1.0
        assert isinstance(justification, dict)
        assert "explained_tool_calls_outputs" in justification
        assert isinstance(justification["explained_tool_calls_outputs"], dict)
        assert "_result" in justification["explained_tool_calls_outputs"]

    def test_empty_actual_list(self) -> None:
        """Test when actual list is empty but expected is not."""
        expected = [ToolOutput(name="tool1", output="output1")]
        score, justification = tool_calls_output_score([], expected, strict=False)

        assert score == 0.0
        assert isinstance(justification["explained_tool_calls_outputs"], dict)
        assert "_result" in justification["explained_tool_calls_outputs"]

    def test_empty_expected_list(self) -> None:
        """Test when expected list is empty but actual is not."""
        actual = [ToolOutput(name="tool1", output="output1")]
        score, justification = tool_calls_output_score(actual, [], strict=False)

        assert score == 0.0
        assert isinstance(justification["explained_tool_calls_outputs"], dict)
        assert "_result" in justification["explained_tool_calls_outputs"]

    def test_perfect_match_non_strict(self) -> None:
        """Test perfect match in non-strict mode."""
        actual = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool2", output="output2"),
        ]
        expected = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool2", output="output2"),
        ]
        score, justification = tool_calls_output_score(actual, expected, strict=False)

        assert score == 1.0
        # Check that justifications use per-tool indexed keys
        justification_keys = list(justification["explained_tool_calls_outputs"].keys())
        assert "tool1_0" in justification_keys
        assert "tool2_0" in justification_keys

    def test_perfect_match_strict(self) -> None:
        """Test perfect match in strict mode."""
        actual = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool2", output="output2"),
        ]
        expected = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool2", output="output2"),
        ]
        score, justification = tool_calls_output_score(actual, expected, strict=True)

        assert score == 1.0

    def test_partial_match_non_strict(self) -> None:
        """Test partial match in non-strict mode."""
        actual = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool2", output="wrong_output"),
        ]
        expected = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool2", output="output2"),
        ]
        score, justification = tool_calls_output_score(actual, expected, strict=False)

        assert score == 0.5  # 1 out of 2 matches
        # Check individual scores in justification
        justification_values = list(
            justification["explained_tool_calls_outputs"].values()
        )
        assert any("Score: 1.0" in val for val in justification_values)
        assert any("Score: 0.0" in val for val in justification_values)

    def test_mismatch_strict_early_return(self) -> None:
        """Test mismatch in strict mode (early return)."""
        actual = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool2", output="wrong_output"),
        ]
        expected = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool2", output="output2"),
        ]
        score, justification = tool_calls_output_score(actual, expected, strict=True)

        # Should return 0 immediately on first mismatch
        assert score == 0.0
        # Should only contain the failing tool call in justification
        assert len(justification["explained_tool_calls_outputs"]) == 1

    def test_duplicate_tool_names(self) -> None:
        """Test with duplicate tool names (one-to-one matching)."""
        actual = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool1", output="output2"),
        ]
        expected = [
            ToolOutput(name="tool1", output="output1"),
            ToolOutput(name="tool1", output="output2"),
        ]
        score, justification = tool_calls_output_score(actual, expected, strict=False)

        assert score == 1.0
        # Should have per-tool indexed keys to distinguish duplicate tool names
        justification_keys = list(justification["explained_tool_calls_outputs"].keys())
        assert "tool1_0" in justification_keys
        assert "tool1_1" in justification_keys


class TestExtractionFunctions:
    """Test extraction functions used by evaluators."""

    @pytest.fixture
    def sample_spans(self) -> list[Any]:
        """Create sample ReadableSpan objects for testing."""
        from opentelemetry.sdk.trace import ReadableSpan

        return [
            ReadableSpan(
                name="tool1",
                start_time=0,
                end_time=1,
                attributes={
                    "tool.name": "tool1",
                    "input.value": "{'arg1': 'value1', 'arg2': 42}",
                    "output.value": '{"content": "result1"}',
                },
            ),
            ReadableSpan(
                name="tool2",
                start_time=1,
                end_time=2,
                attributes={
                    "tool.name": "tool2",
                    "input.value": "{'param': 'test'}",
                    "output.value": '{"content": "result2"}',
                },
            ),
            ReadableSpan(
                name="non_tool_span",
                start_time=2,
                end_time=3,
                attributes={
                    "span.type": "other",
                    "some.data": "value",
                },
            ),
            ReadableSpan(
                name="tool3",
                start_time=3,
                end_time=4,
                attributes={
                    "tool.name": "tool3",
                    "input.value": "{}",
                    "output.value": '{"content": ""}',
                },
            ),
        ]

    @pytest.fixture
    def spans_with_json_input(self) -> list[Any]:
        """Create spans with JSON string input values."""
        from opentelemetry.sdk.trace import ReadableSpan

        return [
            ReadableSpan(
                name="json_tool",
                start_time=0,
                end_time=1,
                attributes={
                    "tool.name": "json_tool",
                    "input.value": '{"key": "value", "number": 123}',
                    "output.value": '{"content": "json_result"}',
                },
            ),
        ]

    @pytest.fixture
    def spans_with_dict_input(self) -> list[Any]:
        """Create spans with dict input values."""
        from opentelemetry.sdk.trace import ReadableSpan

        return [
            ReadableSpan(
                name="dict_tool",
                start_time=0,
                end_time=1,
                attributes={  # pyright: ignore[reportArgumentType]
                    "tool.name": "dict_tool",
                    "input.value": {"direct": "dict", "num": 456},
                    "output.value": {"content": "dict_result"},
                },
            ),
        ]

    @pytest.fixture
    def spans_with_invalid_input(self) -> list[Any]:
        """Create spans with invalid input values (for testing input parsing)."""
        from opentelemetry.sdk.trace import ReadableSpan

        return [
            ReadableSpan(
                name="invalid_tool",
                start_time=0,
                end_time=1,
                attributes={
                    "tool.name": "invalid_tool",
                    "input.value": "invalid json {",
                    "output.value": '{"content": "invalid_result"}',
                },
            ),
        ]

    def test_extract_tool_calls_names_empty(self) -> None:
        """Test tool call name extraction with empty list."""
        result = extract_tool_calls_names([])
        assert isinstance(result, list)
        assert result == []

    def test_extract_tool_calls_names_with_tools(self, sample_spans: list[Any]) -> None:
        """Test tool call name extraction with actual tool spans."""
        result = extract_tool_calls_names(sample_spans)

        assert isinstance(result, list)
        assert len(result) == 3  # Only spans with tool.name attribute
        assert result == ["tool1", "tool2", "tool3"]

    def test_extract_tool_calls_names_preserves_order(
        self, sample_spans: list[Any]
    ) -> None:
        """Test that tool call name extraction preserves order."""
        # Reverse the spans to test order preservation
        reversed_spans = list(reversed(sample_spans))
        result = extract_tool_calls_names(reversed_spans)

        # Should be in reverse order since we reversed the input
        expected = ["tool3", "tool2", "tool1"]
        assert result == expected

    def test_extract_tool_calls_names_filters_non_tool_spans(
        self, sample_spans: list[Any]
    ) -> None:
        """Test that non-tool spans are filtered out."""
        result = extract_tool_calls_names(sample_spans)

        # Should not include 'non_tool_span' which doesn't have tool.name
        assert "non_tool_span" not in result
        assert len(result) == 3

    def test_extract_tool_calls_empty(self) -> None:
        """Test tool call extraction with empty list."""
        result = extract_tool_calls([])
        assert isinstance(result, list)
        assert result == []

    def test_extract_tool_calls_with_string_input(
        self, sample_spans: list[Any]
    ) -> None:
        """Test tool call extraction with string input values."""
        result = extract_tool_calls(sample_spans)

        assert isinstance(result, list)
        assert len(result) == 3

        # Check first tool call
        tool1 = result[0]
        assert tool1.name == "tool1"
        assert tool1.args == {"arg1": "value1", "arg2": 42}

        # Check second tool call
        tool2 = result[1]
        assert tool2.name == "tool2"
        assert tool2.args == {"param": "test"}

        # Check third tool call (empty args)
        tool3 = result[2]
        assert tool3.name == "tool3"
        assert tool3.args == {}

    def test_extract_tool_calls_with_dict_input(
        self, spans_with_dict_input: list[Any]
    ) -> None:
        """Test tool call extraction with direct dict input values."""
        result = extract_tool_calls(spans_with_dict_input)

        assert len(result) == 1
        tool_call = result[0]
        assert tool_call.name == "dict_tool"
        assert tool_call.args == {"direct": "dict", "num": 456}

    def test_extract_tool_calls_with_invalid_input(
        self, spans_with_invalid_input: list[Any]
    ) -> None:
        """Test tool call extraction with invalid JSON input."""
        result = extract_tool_calls(spans_with_invalid_input)

        assert len(result) == 1
        tool_call = result[0]
        assert tool_call.name == "invalid_tool"
        assert tool_call.args == {}  # Should default to empty dict on parse error

    def test_extract_tool_calls_missing_input_value(self) -> None:
        """Test tool call extraction when input.value is missing."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="missing_input_tool",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "missing_input_tool",
                # No input.value attribute
                "output.value": "result",
            },
        )

        result = extract_tool_calls([span])
        assert len(result) == 1
        assert result[0].name == "missing_input_tool"
        assert result[0].args == {}

    def test_extract_tool_calls_outputs_empty(self) -> None:
        """Test tool call output extraction with empty list."""
        result = extract_tool_calls_outputs([])
        assert isinstance(result, list)
        assert result == []

    def test_extract_tool_calls_outputs_with_tools(
        self, sample_spans: list[Any]
    ) -> None:
        """Test tool call output extraction with actual tool spans."""
        result = extract_tool_calls_outputs(sample_spans)

        assert isinstance(result, list)
        assert len(result) == 3  # Only spans with tool.name attribute

        # Check outputs
        assert result[0].name == "tool1"
        assert result[0].output == "result1"

        assert result[1].name == "tool2"
        assert result[1].output == "result2"

        assert result[2].name == "tool3"
        assert result[2].output == ""

    def test_extract_tool_calls_outputs_missing_output_value(self) -> None:
        """Test tool call output extraction when output.value is missing."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="missing_output_tool",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "missing_output_tool",
                "input.value": "{}",
                # No output.value attribute
            },
        )

        result = extract_tool_calls_outputs([span])
        assert len(result) == 1
        assert result[0].name == "missing_output_tool"
        assert result[0].output == ""  # Should default to empty string

    def test_extract_tool_calls_outputs_preserves_order(
        self, sample_spans: list[Any]
    ) -> None:
        """Test that tool call output extraction preserves order."""
        result = extract_tool_calls_outputs(sample_spans)

        # Should match the order of spans with tool.name
        expected_names = ["tool1", "tool2", "tool3"]
        actual_names = [output.name for output in result]
        assert actual_names == expected_names

    def test_extract_tool_calls_outputs_filters_non_tool_spans(
        self, sample_spans: list[Any]
    ) -> None:
        """Test that non-tool spans are filtered out from outputs."""
        result = extract_tool_calls_outputs(sample_spans)

        # Should not include outputs from spans without tool.name
        output_names = [output.name for output in result]
        assert "non_tool_span" not in output_names
        assert len(result) == 3

    def test_extractors_skip_synthesized_tool_spans(self) -> None:
        """Spans tagged with tool.synthesized=True (BPMN container spans
        synthesized for trajectory rendering) must be filtered from all three
        per-call extractors so they don't pollute tool-call evaluator actuals.
        """
        from opentelemetry.sdk.trace import ReadableSpan

        synth_process = ReadableSpan(
            name="Instance: abc",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "FlowExecution",
                "tool.synthesized": True,
                "input.value": '{"instanceId": "abc"}',
                "output.value": "Status: Completed",
            },
        )
        synth_element = ReadableSpan(
            name="Autonomous Agent",
            start_time=2,
            end_time=3,
            attributes={
                "tool.name": "ServiceTask: Autonomous Agent",
                "tool.synthesized": True,
                "input.value": "{}",
                "output.value": "Status: Completed",
            },
        )
        real_tool = ReadableSpan(
            name="Tool call - web_search",
            start_time=4,
            end_time=5,
            attributes={
                "tool.name": "web_search",
                "input.value": '{"query": "x"}',
                "output.value": '{"content": "ok"}',
            },
        )

        spans = [synth_process, synth_element, real_tool]

        assert extract_tool_calls_names(spans) == ["web_search"]
        calls = extract_tool_calls(spans)
        assert [c.name for c in calls] == ["web_search"]
        outputs = extract_tool_calls_outputs(spans)
        assert [o.name for o in outputs] == ["web_search"]

    def test_all_extraction_functions_consistent(self, sample_spans: list[Any]) -> None:
        """Test that all extraction functions return consistent results."""
        names = extract_tool_calls_names(sample_spans)
        calls = extract_tool_calls(sample_spans)
        outputs = extract_tool_calls_outputs(sample_spans)

        # All should return the same number of items
        assert len(names) == len(calls) == len(outputs)

        # Names should match across all extractions
        call_names = [call.name for call in calls]
        output_names = [output.name for output in outputs]

        assert names == call_names == output_names

    def test_extract_tool_calls_outputs_with_invalid_json(self) -> None:
        """Test tool call output extraction with invalid JSON in output.value."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="invalid_json_output_tool",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "invalid_json_output_tool",
                "input.value": "{}",
                "output.value": "not valid json {",
            },
        )

        result = extract_tool_calls_outputs([span])
        assert len(result) == 1
        assert result[0].name == "invalid_json_output_tool"
        # Should use the string as-is when JSON parsing fails
        assert result[0].output == "not valid json {"

    def test_extract_tool_calls_outputs_json_without_content(self) -> None:
        """Test tool call output extraction with JSON that has no content field."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="no_content_tool",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "no_content_tool",
                "input.value": "{}",
                "output.value": '{"status": "success", "data": "some data"}',
            },
        )

        result = extract_tool_calls_outputs([span])
        assert len(result) == 1
        assert result[0].name == "no_content_tool"
        # Should default to empty string when content field is missing
        assert result[0].output == ""

    def test_extract_tool_calls_outputs_with_dict_output(self) -> None:
        """Test tool call output extraction when output.value is already a dict."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="dict_output_tool",
            start_time=0,
            end_time=1,
            attributes={  # pyright: ignore[reportArgumentType]
                "tool.name": "dict_output_tool",
                "input.value": "{}",
                "output.value": {"content": "dict output value"},
            },
        )

        result = extract_tool_calls_outputs([span])
        assert len(result) == 1
        assert result[0].name == "dict_output_tool"
        assert result[0].output == "dict output value"

    def test_extract_tool_calls_outputs_with_dict_without_content(self) -> None:
        """Test tool call output extraction when output.value is a dict without content field."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="dict_no_content_tool",
            start_time=0,
            end_time=1,
            attributes={  # pyright: ignore[reportArgumentType]
                "tool.name": "dict_no_content_tool",
                "input.value": "{}",
                "output.value": {"result": "some result", "status": "ok"},
            },
        )

        result = extract_tool_calls_outputs([span])
        assert len(result) == 1
        assert result[0].name == "dict_no_content_tool"
        # Should default to empty string when content field is missing from dict
        assert result[0].output == ""

    def test_extract_tool_calls_outputs_with_non_string_non_dict(self) -> None:
        """Test tool call output extraction with non-string, non-dict output.value."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="numeric_output_tool",
            start_time=0,
            end_time=1,
            attributes={  # pyright: ignore[reportArgumentType]
                "tool.name": "numeric_output_tool",
                "input.value": "{}",
                "output.value": 12345,
            },
        )

        result = extract_tool_calls_outputs([span])
        assert len(result) == 1
        assert result[0].name == "numeric_output_tool"
        # Should convert to string for non-string, non-dict types
        assert result[0].output == "12345"

    def test_extract_tool_calls_outputs_with_json_non_dict_value(self) -> None:
        """Test tool call output extraction when JSON parses to non-dict (e.g., array)."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="json_array_tool",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "json_array_tool",
                "input.value": "{}",
                "output.value": '["item1", "item2", "item3"]',
            },
        )

        result = extract_tool_calls_outputs([span])
        assert len(result) == 1
        assert result[0].name == "json_array_tool"
        # Should use the original string when parsed JSON is not a dict
        assert result[0].output == '["item1", "item2", "item3"]'


class TestIdAwareExtraction:
    """Verify tool.id propagation through the three extractors, plus the
    include_args=False optimization and the JSON-first parse fallback.
    """

    def test_extractors_read_tool_id_when_present(self) -> None:
        """When a span carries `tool.id`, it must surface on ToolCall/ToolOutput.id."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="Tool call - Web_Search",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "Web_Search",
                "tool.id": "7abae702-f898-4cc9-95f1-c365b9a857f9",
                "input.value": "{}",
                "output.value": '{"content": "ok"}',
            },
        )
        calls = extract_tool_calls([span])
        outputs = extract_tool_calls_outputs([span])
        assert calls[0].id == "7abae702-f898-4cc9-95f1-c365b9a857f9"
        assert calls[0].name == "Web_Search"
        assert outputs[0].id == "7abae702-f898-4cc9-95f1-c365b9a857f9"
        assert outputs[0].name == "Web_Search"

    def test_extractors_preserve_falsy_but_present_tool_id(self) -> None:
        """tool.id of 0 or empty string is unusual but legal — must not be silently dropped.

        Original code used `if tool_id` which would treat 0 / '' as missing.
        Fix uses `is not None`.
        """
        from opentelemetry.sdk.trace import ReadableSpan

        for falsy_id in (0, "", False):
            span = ReadableSpan(
                name="t",
                start_time=0,
                end_time=1,
                attributes={
                    "tool.name": "f",
                    "tool.id": falsy_id,
                    "input.value": "{}",
                    "output.value": '{"content": "ok"}',
                },
            )
            calls = extract_tool_calls([span])
            outputs = extract_tool_calls_outputs([span])
            assert calls[0].id == str(falsy_id), f"falsy id {falsy_id!r} was dropped"
            assert outputs[0].id == str(falsy_id), f"falsy id {falsy_id!r} was dropped"

    def test_extract_tool_calls_parses_json_literals(self) -> None:
        """input.value with JSON `true`/`false`/`null` should parse cleanly.

        `ast.literal_eval` doesn't recognise those tokens (Python uses
        True/False/None); the extractor now tries `json.loads` first and only
        falls back to `ast.literal_eval` on JSON parse failure.
        """
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="t",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "t",
                "input.value": '{"a": true, "b": false, "c": null}',
            },
        )
        calls = extract_tool_calls([span])
        assert calls[0].args == {"a": True, "b": False, "c": None}

    def test_extract_tool_calls_falls_back_to_python_literal(self) -> None:
        """Single-quoted Python dict repr (the historical input shape) still parses."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="t",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "t",
                "input.value": "{'a': 1, 'b': 'two'}",  # JSON-invalid, Python-valid
            },
        )
        calls = extract_tool_calls([span])
        assert calls[0].args == {"a": 1, "b": "two"}

    def test_extract_tool_calls_non_dict_parsed_result_yields_empty_args(self) -> None:
        """If input.value parses to a non-dict (e.g. a bare string), args→{}.

        Avoids pydantic validation failures from feeding a non-dict into
        ToolCall(args=...).
        """
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="t",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "t",
                "input.value": '"hello"',  # JSON-valid string, not a dict
            },
        )
        calls = extract_tool_calls([span])
        assert calls[0].args == {}

    def test_extract_tool_calls_include_args_false_skips_parse(self) -> None:
        """With include_args=False, broken input.value is not parsed and doesn't raise.

        Used by count / order evaluators that don't need args.
        """
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="t",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "t",
                "tool.id": "abc",
                "input.value": "this is not valid python or json{{{",
            },
        )
        calls = extract_tool_calls([span], include_args=False)
        assert len(calls) == 1
        assert calls[0].name == "t"
        assert calls[0].id == "abc"
        assert calls[0].args == {}  # short-circuited, not parsed

    def test_extractors_default_id_to_none_when_absent(self) -> None:
        """Spans without `tool.id` produce ToolCall/ToolOutput with id=None (back-compat)."""
        from opentelemetry.sdk.trace import ReadableSpan

        span = ReadableSpan(
            name="Tool call - legacy",
            start_time=0,
            end_time=1,
            attributes={
                "tool.name": "legacy_tool",
                "input.value": "{}",
                "output.value": '{"content": "ok"}',
            },
        )
        calls = extract_tool_calls([span])
        outputs = extract_tool_calls_outputs([span])
        assert calls[0].id is None
        assert outputs[0].id is None


class TestIdAwareMatching:
    """Verify id-aware matching across all four tool-call scoring functions.

    For each function: an Expected criterion authored against the tool's id
    matches the actual call when the actual carries the same id, even if the
    `name` differs (the common case after a tool rename or the
    'Web Search' → 'Web_Search' display-vs-runtime divergence).
    """

    def test_args_score_matches_by_id_when_names_differ(self) -> None:
        """Expected keyed by id matches actual with same id but different name."""
        from uipath.eval._helpers.evaluators_helpers import tool_calls_args_score

        actual = [ToolCall(name="Web_Search", id="uuid-1", args={"q": "x"})]
        expected = [ToolCall(name="Web Search", id="uuid-1", args={"q": "x"})]
        score, _ = tool_calls_args_score(actual, expected)
        assert score == 1.0

    def test_args_score_strict_kind_no_id_fallback(self) -> None:
        """Strict kind: actual has id → id-only mode, no name fallback even when actual.name matches expected.name."""
        from uipath.eval._helpers.evaluators_helpers import tool_calls_args_score

        actual = [ToolCall(name="Web_Search", id="uuid-1", args={"q": "x"})]
        expected = [ToolCall(name="Web_Search", args={"q": "x"})]
        score, _ = tool_calls_args_score(actual, expected)
        assert score == 0.0  # actual.id="uuid-1" != expected.name="Web_Search"

    def test_args_score_name_only_when_actual_has_no_id(self) -> None:
        """When actual has no id, sanitised-name comparison is the only path."""
        from uipath.eval._helpers.evaluators_helpers import tool_calls_args_score

        actual = [ToolCall(name="Web_Search", args={"q": "x"})]
        expected = [ToolCall(name="Web Search", args={"q": "x"})]
        score, _ = tool_calls_args_score(actual, expected)
        assert score == 1.0

    def test_args_score_no_match_when_ids_differ(self) -> None:
        """Different ids → no match even with same name."""
        from uipath.eval._helpers.evaluators_helpers import tool_calls_args_score

        actual = [ToolCall(name="Web_Search", id="uuid-A", args={"q": "x"})]
        expected = [ToolCall(name="Web_Search", id="uuid-B", args={"q": "x"})]
        score, _ = tool_calls_args_score(actual, expected)
        assert score == 0.0

    def test_output_score_matches_by_id(self) -> None:
        from uipath.eval._helpers.evaluators_helpers import tool_calls_output_score

        actual = [ToolOutput(name="Web_Search", id="uuid-1", output="ok")]
        expected = [ToolOutput(name="Web Search", id="uuid-1", output="ok")]
        score, _ = tool_calls_output_score(actual, expected)
        assert score == 1.0

    def test_count_by_name_and_id_helper(self) -> None:
        """Strict per-call kind: id-keyed when call has id, name-keyed otherwise — never both."""
        from uipath.eval._helpers.evaluators_helpers import (
            count_tool_calls_by_name_and_id,
        )

        calls = [
            ToolCall(name="Web_Search", id="uuid-1", args={}),
            ToolCall(name="Web_Search", id="uuid-1", args={}),
            ToolCall(name="get_temp", args={}),  # no id
        ]
        counts = count_tool_calls_by_name_and_id(calls)
        assert counts == {"uuid-1": 2, "get_temp": 1}
        # Name key is NOT populated when id is present — kind separation.
        assert "Web_Search" not in counts

    def test_order_score_with_ids_matches_id_keyed_expected(self) -> None:
        """Strict kind: actual has id → only id-keyed expected matches; legacy name-keyed against id-bearing actual is a miss."""
        from uipath.eval._helpers.evaluators_helpers import (
            tool_calls_order_score_with_ids,
        )

        actual = [
            ToolCall(name="Web_Search", id="uuid-1", args={}),
            ToolCall(name="Web_Search", id="uuid-1", args={}),
        ]
        # Expected authored by id matches.
        score, _ = tool_calls_order_score_with_ids(actual, ["uuid-1", "uuid-1"])
        assert score == 1.0
        # Expected authored by name against id-bearing actual is a miss (no cross-kind).
        score, _ = tool_calls_order_score_with_ids(actual, ["Web_Search", "Web_Search"])
        assert score == 0.0
        # Mixed expected: only the id-keyed element matches.
        score, _ = tool_calls_order_score_with_ids(actual, ["uuid-1", "Web_Search"])
        assert 0.0 < score < 1.0

    def test_order_score_with_ids_back_compat_when_id_absent(self) -> None:
        """When actual has no ids (legacy traces), comparison is name-only."""
        from uipath.eval._helpers.evaluators_helpers import (
            tool_calls_order_score_with_ids,
        )

        actual = [
            ToolCall(name="get_temp", args={}),
            ToolCall(name="get_humidity", args={}),
        ]
        score, _ = tool_calls_order_score_with_ids(actual, ["get_temp", "get_humidity"])
        assert score == 1.0


class TestSanitizedNameMatch:
    """Sanitised-name fallback in ``_match_key`` / ``_calls_match`` — id-equality wins first."""

    @staticmethod
    def _reference_sanitize(name: str) -> str:
        """Pinned copy of ``uipath_langchain.agent.tools.utils.sanitize_tool_name``."""
        import re

        trim_whitespaces = "_".join(name.split())
        sanitized = re.sub(r"[^a-zA-Z0-9_-]", "", trim_whitespaces)
        return sanitized[:64]

    @pytest.mark.parametrize(
        "raw",
        [
            "Web Search",
            "Google Sheets / Read",
            "Add Numbers",
            "tool with spaces and (parens)",
            "snake_case_tool",
            "kebab-case-tool",
            "alreadySanitised",
            "  multiple   whitespace  ",
            "very-long-name-" + "x" * 100,
            "",
        ],
    )
    def test_normalize_matches_langchain_reference(self, raw: str) -> None:
        assert _sanitize_tool_name(raw) == self._reference_sanitize(raw)

    def test_normalize_handles_none(self) -> None:
        assert _sanitize_tool_name(None) == ""

    def test_match_key_display_vs_sanitised(self) -> None:
        assert _match_key("Web_Search", None, "Web Search") is True

    def test_match_key_id_wins_when_present(self) -> None:
        assert _match_key("Web_Search", "webSearch1", "webSearch1") is True
        # Strict kind: actual has id → display-name expected is rejected (no cross-kind).
        assert _match_key("Web_Search", "webSearch1", "Web Search") is False

    def test_match_key_mismatch_after_sanitising(self) -> None:
        assert _match_key("Web_Search", None, "Image_Search") is False

    def test_calls_match_display_vs_sanitised(self) -> None:
        actual = ToolCall(name="Web_Search", args={})
        expected = ToolCall(name="Web Search", args={})
        assert _calls_match(actual, expected) is True

    def test_calls_match_id_equality_unchanged(self) -> None:
        actual = ToolCall(name="Web_Search", id="webSearch1", args={})
        expected = ToolCall(name="totally different", id="webSearch1", args={})
        assert _calls_match(actual, expected) is True

    def test_calls_match_by_name_when_the_call_has_no_id(self) -> None:
        call = ToolCall(name="GetPrice", args={})
        output = ToolOutput(name="GetPrice", output="x")
        for name, matches in (("GetPrice", True), ("GetStock", False)):
            expected_call = ToolCall(name=name, id="id1", args={})
            assert _calls_match(call, expected_call) is matches
            expected_output = ToolOutput(name=name, id="id1", output="x")
            assert _calls_match(output, expected_output) is matches

    def test_calls_match_output_display_vs_sanitised(self) -> None:
        actual = ToolOutput(name="Web_Search", output="x")
        expected = ToolOutput(name="Web Search", output="x")
        assert _calls_match(actual, expected) is True

    def test_count_score_display_name_matches_sanitised_actual(self) -> None:
        actual = {"Web_Search": 2}
        expected = {"Web Search": ("==", 2)}
        score, _ = tool_calls_count_score(actual, expected)
        assert score == 1.0

    @pytest.mark.parametrize("expected_name", ["Get_Price", "Get Price"])
    @pytest.mark.parametrize("actual_name", ["Get_Price", "Get Price"])
    def test_count_score_finds_either_spelling(
        self, actual_name: str, expected_name: str
    ) -> None:
        actual = {actual_name: 1, "Other Tool": 3}
        assert tool_calls_count_score(actual, {expected_name: ("==", 1)})[0] == 1.0
        assert tool_calls_count_score(actual, {expected_name: ("==", 0)})[0] == 0.0

    def test_count_score_adds_up_other_spellings(self) -> None:
        actual = {"Get Price": 1, "Get  Price": 2}
        score, _ = tool_calls_count_score(actual, {"Get_Price": ("==", 3)})
        assert score == 1.0

    def test_count_score_keeps_names_without_allowed_characters_apart(self) -> None:
        actual = {"計算": 2}
        score, _ = tool_calls_count_score(actual, {"検索": ("==", 0)})
        assert score == 1.0

    @pytest.mark.parametrize("subset", [True, False])
    @pytest.mark.parametrize(
        "actual,expected,score",
        [
            (True, 1, 0.0),
            (0, False, 0.0),
            ([True], [1], 0.0),
            ({"a": [False]}, {"a": [0]}, 0.0),
            (True, True, 1.0),
            (1, 1.0, 1.0),
            ({"a": [False, 1]}, {"a": [False, 1]}, 1.0),
        ],
    )
    def test_args_score_tells_booleans_from_numbers(
        self, actual: Any, expected: Any, score: float, subset: bool
    ) -> None:
        result, _ = tool_calls_args_score(
            [ToolCall(name="print", args={"value": actual})],
            [ToolCall(name="print", args={"value": expected})],
            subset=subset,
        )
        assert result == score

    def test_count_score_id_keyed_expected_still_wins(self) -> None:
        actual = {"Web_Search": 1, "webSearch1": 1}
        expected = {"webSearch1": (">=", 1)}
        score, _ = tool_calls_count_score(actual, expected)
        assert score == 1.0


class TestTraceToStrAgentOutput:
    """``trace_to_str`` must carry the workload's own output, not just its tool calls.

    Regression guard for AE-2147: the trajectory judge reads the run through
    ``{{AgentRunHistory}}`` only, so an output missing from this string is an
    output the judge cannot grade.
    """

    @staticmethod
    def _web_search_span() -> Any:
        from opentelemetry.sdk.trace import ReadableSpan

        return ReadableSpan(
            name="Web_Search",
            start_time=1_756_233_000_000_000_000,
            end_time=1_756_233_007_000_000_000,
            attributes={
                "openinference.span.kind": "TOOL",
                "tool.name": "Web_Search",
                "input.value": "{}",
                "output.value": "{}",
            },
        )

    def test_includes_workload_output(self) -> None:
        history = trace_to_str(
            [self._web_search_span()],
            workload_output={
                "search_results_answer": "Argentina won the most recent FIFA World Cup."
            },
        )

        assert "Tool Call Response - Web_Search" in history
        assert "Agent Output:" in history
        assert "Argentina won the most recent FIFA World Cup." in history

    def test_output_comes_after_the_tool_calls(self) -> None:
        history = trace_to_str(
            [self._web_search_span()],
            workload_output={"answer": "Argentina"},
        )

        assert history.index("Tool Call Response") < history.index("Agent Output:")

    def test_string_output_is_rendered_verbatim(self) -> None:
        history = trace_to_str([], workload_output="Argentina")

        assert history.strip() == "Agent Output:\nArgentina"

    def test_non_ascii_output_stays_readable(self) -> None:
        history = trace_to_str([], workload_output={"answer": "¿cómo estás?"})

        assert '"answer": "¿cómo estás?"' in history

    def test_output_omitted_when_not_supplied(self) -> None:
        history = trace_to_str([self._web_search_span()])

        assert "Agent Output:" not in history

    def test_empty_output_is_still_reported(self) -> None:
        history = trace_to_str([self._web_search_span()], workload_output={})

        assert "Agent Output:\n{}" in history

    def test_unserialisable_output_falls_back_to_repr(self) -> None:
        """A judge run must not die because an output holds a non-JSON value."""
        sentinel = object()

        history = trace_to_str([], workload_output={"handle": sentinel})

        assert "Agent Output:" in history
        assert repr(sentinel) in history

    @staticmethod
    def _low_code_spans(name: str, second: int) -> list[Any]:
        """Return the two spans that a low-code agent writes for one tool call."""
        from opentelemetry.sdk.trace import ReadableSpan

        start = (1_756_233_000 + second) * 1_000_000_000
        end = start + 5_000_000_000
        return [
            ReadableSpan(
                name=f"Tool call - {name}",
                start_time=start,
                end_time=end,
                attributes={
                    "tool.name": name,
                    "uipath.custom_instrumentation": True,
                    "input": '{"item": "apple"}',
                    "output": '{"price": 3}',
                },
            ),
            ReadableSpan(
                name=name,
                start_time=start + 1,
                end_time=end + 1,
                attributes={
                    "tool.name": name,
                    "openinference.span.kind": "TOOL",
                    "input.value": '{"item": "apple"}',
                    "output.value": '{"content": "3"}',
                },
            ),
        ]

    def test_a_call_with_two_spans_is_rendered_once(self) -> None:
        spans = [
            *self._low_code_spans("GetPrice", 10),
            *self._low_code_spans("GetPrice", 30),
        ]

        history = trace_to_str(spans)

        assert history.count("Tool: GetPrice") == 2
        assert history.count('Arguments: {"item": "apple"}') == 2
        assert history.count('{"content": "3"}') == 2

    def test_a_call_with_only_a_uipath_span_keeps_its_arguments(self) -> None:
        uipath_span, _ = self._low_code_spans("GetPrice", 10)
        _, later_call = self._low_code_spans("GetPrice", 30)

        history = trace_to_str([uipath_span, later_call])

        assert history.count("Tool: GetPrice") == 2
        assert history.count('Arguments: {"item": "apple"}') == 2
        assert '{"price": 3}' in history

    def test_parallel_calls_are_paired_one_to_one(self) -> None:
        """A framework span accounts for one call, even when both calls overlap."""
        apple, _ = self._low_code_spans("GetPrice", 10)
        pear, pear_framework = self._low_code_spans("GetPrice", 11)
        pear._attributes = {**pear.attributes, "input": '{"item": "pear"}'}
        # The framework reports a tool's only text argument without its name.
        pear_framework._attributes = {
            **pear_framework.attributes,
            "input.value": "pear",
        }

        history = trace_to_str([apple, pear, pear_framework])

        assert history.count("Tool: GetPrice") == 2
        assert history.count('Arguments: {"item": "apple"}') == 1
        assert history.count('Arguments: {"item": "pear"}') == 1
        assert history.count('{"price": 3}') == 1
        assert history.count('{"content": "3"}') == 1
