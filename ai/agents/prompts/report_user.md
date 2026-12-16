Candidate level: {difficulty}
Scores: {scores}

Each topic, with the code shown (each snippet has an id like [S1] and numbered lines) and the grader's notes on each answer:

{topics}

Write:
- summary: 3-5 sentences on how the candidate did overall, at this level
- strengths: up to {max_strengths} short points the candidate showed
- suggestions: up to {max_suggestions}, most important first, each with:
  - area: the topic's area
  - title: a short name for what to improve
  - detail: 1-3 sentences on what to learn or change, and why
  - snippet_id: the id of the snippet it is about, or null if it is about no snippet
  - line_start, line_end: the lines in that snippet it is about, or null for the whole snippet
  - priority: high, medium or low
