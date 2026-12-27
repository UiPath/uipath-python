import pytest

from uipath_evals.scoring.csv_match import (
    extract_csv_content,
    extract_single_record,
    parse_target_columns,
    values_match,
)


def test_columns_match_in_any_order_and_case() -> None:
    columns = parse_target_columns(" id , Name ")
    actual = extract_single_record("name,ID,other\n Ada ,1,x\n", columns)
    expected = extract_single_record("id,Name\n1,Ada\n", columns)
    assert actual == {"id": "1", "Name": "Ada"}
    assert values_match(actual, expected)
    assert not values_match(actual, {**expected, "Name": "ada"})


@pytest.mark.parametrize(
    "content,message",
    [
        ("name\nAda\n", "Missing columns: id"),
        ("id\n", "one data row"),
        ("", "must contain headers"),
    ],
)
def test_invalid_csv(content: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        extract_single_record(content, ["id"])


def test_a_short_row_reads_as_empty() -> None:
    assert extract_single_record("id,name\n1\n", ["name"]) == {"name": ""}


def test_csv_content_of_each_output_shape() -> None:
    assert extract_csv_content({"content": "a\n1"}) == "a\n1"
    assert extract_csv_content({"a": 1}) == '{"a": 1}'
    assert extract_csv_content(5) == "5"
    with pytest.raises(ValueError):
        extract_csv_content("  ")
    with pytest.raises(ValueError):
        parse_target_columns(" , ")
