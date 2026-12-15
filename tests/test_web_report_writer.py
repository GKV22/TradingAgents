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


# ── What the header says when the report is not whole ───────────────────────

def test_missing_sections_mean_the_report_is_not_complete():
    line = status_line("Buy", missing=["News Analysis", "Quality Review"])
    assert "Complete —" not in line
    assert "decision: Buy" in line
    assert "News Analysis" in line and "Quality Review" in line


def test_failure_after_the_decision_keeps_the_decision():
    line = status_line("Buy", problem="critic timed out")
    assert "decision: Buy" in line
    assert "critic timed out" in line
    assert "before the final decision" not in line


def test_failure_before_the_decision_says_so():
    line = status_line(None, problem="rate limited <429>")
    assert "Failed before the final decision" in line
    assert "<429>" not in line            # escaped


def test_stopped_run_says_the_owner_stopped_it():
    assert "Stopped before the final decision" in status_line(None, stopped=True)


def test_unknown_rating_points_to_the_decision_section_only_when_it_exists():
    assert "see the Portfolio Manager section" in status_line("Unknown")
    line = status_line("Unknown", missing=["Portfolio Manager Decision"])
    assert "see the Portfolio Manager section" not in line
    assert "Portfolio Manager Decision" in line


def test_unreadable_rating_with_the_flag_is_not_badged_complete():
    from web.report_writer import status_line

    line = status_line("Unknown — DO NOT TRADE")
    assert "Complete" not in line and "unreadable" in line
