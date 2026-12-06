from api.models import AsyncStartRequest, SkillRunRequest


def test_skillrun_accepts_optional_upstream():
    assert SkillRunRequest(topic="hi").upstream is None
    assert SkillRunRequest(topic="hi", upstream="qwen-max").upstream == "qwen-max"


def test_asyncstart_accepts_optional_upstream():
    assert AsyncStartRequest(topic="hi", upstream="qwen-max").upstream == "qwen-max"
