from types import SimpleNamespace

from app import briefing_generator


def test_prompt_contains_only_the_calculated_figures(monkeypatch):
    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Mocked briefing text."))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(briefing_generator, "get_client", lambda: client)

    result = briefing_generator.generate_briefing(
        "January 2024", [("Hackney", "Greater London", 500000, 12.0, 1240)], [("Barking", None, 250000, -8.0, 130)],
        (290000, 1.5, 150000), [("terraced", 240000, 2.0, 40000)], [("London", 530000, -1.0, 20000)], "previous month")

    assert result == "Mocked briefing text."
    prompt = sent["messages"][0]["content"]
    for expected in ("January 2024", "median £290,000, +1.5%", "Hackney, Greater London: median £500,000, +12.0% (1,240 sales)",
                     "Barking: median £250,000, -8.0%", "terraced: median £240,000", "London: median £530,000", "previous month"):
        assert expected in prompt
