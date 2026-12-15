"""Web report header: what the status line says about the final decision."""

from web.report_writer import status_line


def test_status_line_names_the_decision():
    assert "Complete — decision: Overweight" in status_line("Overweight")


def test_status_line_says_when_no_rating_could_be_read():
    line = status_line("Unknown")
    assert "no rating could be read" in line
    assert "decision: Unknown" not in line


def test_status_line_for_a_run_that_stopped_early():
    assert "Incomplete" in status_line(None)


def test_status_line_escapes_html():
    assert "<script>" not in status_line("<script>")
