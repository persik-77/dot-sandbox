# Dot Sandbox: MCP test and usage notes

On December 10, 2026, we ran one small Python fix in a ChatGPT Plus account. Dot used the Dot Sandbox MCP tools directly in its chat. It did not launch Codex or delegate the task.

The test repository had a function that was supposed to remove duplicate names regardless of case, while keeping their original spelling and order. The baseline failed two of four tests. Dot changed only `names.py`, using `str.casefold()` to compare names. An independent rerun of `python -B -m unittest -q` passed all four tests.

## What the usage page showed

| Shared usage limit | Before | After |
| --- | ---: | ---: |
| 5-hour | 100% remaining | 100% remaining |
| Weekly | 73% remaining | 73% remaining |

Both percentages were unchanged on two refreshes after the run. These are the percentages displayed in ChatGPT, not token counts. The chat did not identify the model used for the run. This single test does not establish zero usage or unlimited access.