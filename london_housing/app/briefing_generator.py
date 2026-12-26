import openai
import os
from dotenv import load_dotenv

load_dotenv()

_client = None


def get_client() -> openai.OpenAI:
    global _client
    if _client is None:
        _client = openai.OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    return _client


def _lines(rows):
    return "\n".join(
        f"- {', '.join(str(part) for part in row[:-3] if part)}: median £{row[-3]:,.0f}, {row[-2]:+}% ({row[-1]:,} sales)"
        for row in rows
    )


def generate_briefing(month: str, rising: list, falling: list, overview: tuple, types: list, regions: list,
                      compared_with: str) -> str:
    """Put already-calculated figures into words. The model is never asked to work anything out."""
    prompt = f"""You are a UK property market analyst writing a short briefing.

Period: the three months ending {month}, England and Wales.
Whole market: median £{overview[0]:,.0f}, {overview[1]:+}% on a year earlier ({overview[2]:,} sales registered so far).

By property type, change on a year earlier:
{_lines(types)}

By region, change on a year earlier:
{_lines(regions)}

Districts with the largest rises, compared with {compared_with}:
{_lines(rising)}

Districts with the largest falls, compared with {compared_with}:
{_lines(falling)}

Write 2-3 short paragraphs: the overall picture, then the districts that stand out, then one
caveat about sample sizes or the mix of homes sold. Use only the figures above, quote them
exactly, and do not suggest causes the data cannot show. Plain text, no headings."""

    response = get_client().chat.completions.create(
        model="gpt-4o",
        max_tokens=500,
        messages=[{"role": "user", "content": prompt}]
    )

    return response.choices[0].message.content
