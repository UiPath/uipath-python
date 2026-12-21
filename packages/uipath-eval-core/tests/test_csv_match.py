import pytest

from uipath_eval_core.csv_match import csv_column_match


def test_columns_by_name() -> None:
    assert csv_column_match('id,Name\n1," A,B "\n2,x', 'name,id\n"A,B",1', " name,ID ")
    assert not csv_column_match("name\nA", "NAME\na", "name")


@pytest.mark.parametrize("actual", ["", "id", "name\nA", "id,ID\n1,2", 'id\n"x'])
def test_invalid_record(actual: str) -> None:
    with pytest.raises(ValueError):
        csv_column_match(actual, "id\n1", "id")
