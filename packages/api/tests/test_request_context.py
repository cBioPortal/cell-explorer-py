from cell_explorer_api import request_context


def test_start_current_end():
    assert request_context.current() is None
    token = request_context.start("r1")
    ctx = request_context.current()
    assert ctx.request_id == "r1" and ctx.user_id is None
    ctx.user_id = "u"
    assert request_context.current().user_id == "u"
    request_context.end(token)
    assert request_context.current() is None
