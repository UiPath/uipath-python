import pytest

from uipath_evals.scoring.csv_match import (
    extract_csv_content,
    extract_single_record,
    parse_target_columns,
    split_records,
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
        ("id,name,ID\n1,Ada,2\n", "duplicate headers"),
        ("name,id\nAda\n", "no cell for column: id"),
        ('id\n"1\n', "Invalid CSV format"),
    ],
)
def test_invalid_csv(content: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        extract_single_record(content, ["id"])


def test_rows_after_the_first_are_not_read() -> None:
    assert extract_single_record('id\n1\n"2', ["id"]) == {"id": "1"}


def test_only_a_compared_cell_has_to_be_there() -> None:
    assert extract_single_record("id,name\n1\n", ["id"]) == {"id": "1"}
    assert extract_single_record("id,name\n1,\n", ["name"]) == {"name": ""}


@pytest.mark.parametrize("delimiter", ["\n", "\r\n", "\r", "|", ";\n", "\n\n"])
def test_a_delimiter_in_a_quoted_cell_does_not_end_the_record(delimiter: str) -> None:
    records = ["id,name", f'1,"Ada {delimiter}""L"""', '2,5" pipe', "3,Bob"]
    text = delimiter.join([*records, "", " "])
    assert split_records(text, delimiter) == records


@pytest.mark.parametrize("row", ['"Ada', '"Ada"x'])
def test_records_need_closed_quotes(row: str) -> None:
    with pytest.raises(ValueError, match="Invalid CSV format"):
        split_records(f"name\n{row}\nBob", "\n")


def test_a_cell_can_be_longer_than_the_default_limit_of_python() -> None:
    text = "x" * 140_000
    row = f"Ada,{text}"
    content = f"name,text\n{row}\n"
    assert extract_single_record(content, ["name"]) == {"name": "Ada"}
    assert extract_single_record(content, ["text"]) == {"text": text}
    assert split_records(content, "\n") == ["name,text", row]


def test_csv_content_of_each_output_shape() -> None:
    assert extract_csv_content({"content": "a\n1"}) == "a\n1"
    assert extract_csv_content({"a": 1}) == '{"a": 1}'
    assert extract_csv_content(5) == "5"
    with pytest.raises(ValueError):
        extract_csv_content("  ")
    with pytest.raises(ValueError):
        parse_target_columns(" , ")
