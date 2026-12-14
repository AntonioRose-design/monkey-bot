from app.execution_logs import normalize_log_level


def test_execution_log_levels_are_normalized_without_raising():
    assert normalize_log_level("info") == "INFO"
    assert normalize_log_level(" warn ") == "WARN"
    assert normalize_log_level("WARNING") == "WARN"
    assert normalize_log_level("SUCCESS") == "SUCCESS"
    assert normalize_log_level("error") == "ERROR"
    assert normalize_log_level("DEBUG") == "INFO"
    assert normalize_log_level("custom-level") == "INFO"
    assert normalize_log_level(None) == "INFO"
