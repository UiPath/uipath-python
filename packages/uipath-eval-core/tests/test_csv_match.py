import pytest

from uipath_eval_core.csv_match import csv_column_match


def test_columns_by_name() -> None:
    assert csv_column_match('id,Name\n1," A,B "\n2,x', 'name,id\n"A,B",1', " name,ID ")
    assert not csv_column_match("name\nA", "NAME\na", "name")


@pytest.mark.parametrize("actual", ["", "id", "name\nA", "id,ID\n1,2", 'id\n"x'])
def test_invalid_record(actual: str) -> None:
    with pytest.raises(ValueError):
        csv_column_match(actual, "id\n1", "id")


def test_batch_alignment() -> None:
    from uipath_eval_core.csv_match import csv_record_scores

    rows = csv_record_scores('a,b\r\n"x,y",1\r\nz,2', 'B,A\n1,"x,y"', "a")
    assert [row.match for row in rows] == [True, False]
    assert rows[1].expected is None
    assert csv_record_scores("a|x", "A|x", "a", "|")[0].match
