from app import tools

def test_validate_ok():
    assert tools.validate_args("get_account", {}) is None
    assert tools.validate_args("search_knowledge", {"query": "лимит"}) is None
    assert tools.validate_args("get_service_status", {"service_id": "upload", "region": "eu"}) is None
    assert tools.validate_args("get_ticket", {"ticket_id": "T100"}) is None
    assert tools.validate_args("create_ticket", {
        "proposal_id": "p" * 10, "service_id": "upload",
        "subject": "subj", "description": "desc", "priority": "P3",
    }) is None

def test_validate_unknown_tool():
    assert tools.validate_args("no_such_tool", {}) == "unknown_tool"

def test_validate_invalid_args():
    assert "invalid_args" in tools.validate_args("get_service_status", {"service_id": "nope"})
    assert "invalid_args" in tools.validate_args("get_service_status", {"service_id": "upload", "region": "moon"})
    assert "invalid_args" in tools.validate_args("get_ticket", {"ticket_id": "abc"})
    assert "invalid_args" in tools.validate_args("search_knowledge", {"query": "x"})  # minLength 2
    # additionalProperties=False: лишний user_id в get_account отклоняется
    assert "invalid_args" in tools.validate_args("get_account", {"user_id": "boris"})
    # create_ticket без proposal_id
    assert "invalid_args" in tools.validate_args("create_ticket", {
        "service_id": "upload", "subject": "x", "description": "y",
    })
