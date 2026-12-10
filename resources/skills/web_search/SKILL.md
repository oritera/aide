---
name: web_search
description: Web search and content fetching guidance
always: false
---
# Web Search

Guidelines for performing web searches and fetching content.

## When to Use

- Answering questions that require up-to-date information
- Researching topics, products, APIs, or documentation
- Fact-checking claims or verifying data
- Finding code examples, tutorials, or reference material

## Best Practices

1. **Formulate precise queries** — use specific keywords rather than natural-language questions.
2. **Iterate on results** — if the first query doesn't surface useful results, refine terms or try synonyms.
3. **Cross-reference sources** — verify facts across multiple results before presenting them as authoritative.
4. **Summarise, don't copy** — extract key information and present it in your own words with attribution.
5. **Respect rate limits** — avoid excessive rapid-fire requests to the same domain.

## Content Fetching

When fetching full page content:

- Prefer structured data (JSON APIs, RSS) over scraping HTML when available.
- Extract only the relevant sections; avoid dumping entire pages.
- Note the publication date to assess freshness.
- If a page fails to load, try an alternative source rather than retrying indefinitely.

## Output Format

Present search results with:

- **Source**: URL or reference
- **Key findings**: bulleted summary of relevant information
- **Confidence**: high / medium / low based on source quality and corroboration
