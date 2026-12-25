# Lovable prompt: step 6.2, saved insights and CSV export

Paste the prompt below into Lovable (retailinsight-web) after the backend branch
feat/insights-export is deployed. First replace src/lib/api/types.ts with the generated
build/types.ts (see "Types" at the end).

Note (2026-12-25): the owner pasted an adjusted version of this prompt, with the dashboard's
"Recent insights" as a separate prompt; it is applied in Lovable after the backend merge. The
text below is the original, so Lovable's wording differs from it.

---

Build saved insights and update CSV export. The backend is the only writer: never insert,
update or delete saved_insights, answer_feedback, analysis_runs or messages from the browser.
Reads go through Supabase with the existing RLS policies (own rows only; datasets and
dataset_versions also allow demo rows). Use the generated API types in src/lib/api/types.ts.

## 1. Save an answer as an insight

- On every answer card whose answer has kind "answer" (not a clarifying question or an
  "unsupported" reply), add a "Save insight" button. It opens a dialog with:
  - Title, required, prefilled with the answer's headline (answer.answer.headline) cut to
    120 characters; the user can edit it. Disable Save when the trimmed title is empty or
    longer than 120 characters.
  - Note, optional, up to 1,000 characters, with a counter.
- Save calls POST /api/insights with { analysis_run_id, title, note } (note null when empty).
  - 201: show "Saved to Insights".
  - 200: the answer was already saved; show "Already in your Insights" and do not change it
    (edit it from the Insights page).
  - 404: show "This answer can no longer be saved."
  - 422: show the error message from the response.
- Guests may save insights too (the button is shown for guests).
- After saving, mark the button as "Saved" for that answer. To know which answers are already
  saved when a conversation opens, read saved_insights with
  `select('id, analysis_run_id').in('analysis_run_id', [run ids of the shown answers])`.

## 2. Insights page and dashboard list

Never load the whole answer_json for a list: each copy can hold 50 table rows.

- Query:
  ```ts
  supabase.from('saved_insights')
    .select('id, title, note, pinned, created_at, dataset_id, analysis_run_id,'
      + ' conversation_id:answer_json->>conversation_id,'
      + ' message_id:answer_json->>message_id,'
      + ' headline:answer_json->answer->>headline,'
      + ' version_id:answer_json->result->>dataset_version_id')
    .order('pinned', { ascending: false })
    .order('created_at', { ascending: false })
  ```
  The dashboard's "Recent insights" uses the same query with `.limit(5)`.
- Dataset names: one query `supabase.from('datasets').select('id, name').in('id', [the
  listed dataset_ids])`. A missing name shows "Dataset".
- Each row shows the title, the headline (one line, muted), the dataset name, the saved date
  (created_at, the user's locale) and a pin marker. Actions: Pin/Unpin, Edit, Delete.
  - Pin/Unpin: PATCH /api/insights/{id} with { pinned: true | false }.
  - Edit: a dialog for title and note; PATCH /api/insights/{id} with only the changed
    fields ({ note: null } clears the note).
  - Delete: confirm "Delete this insight? The answer stays in its conversation.", then
    DELETE /api/insights/{id} (204).
  - Any 404: remove the row from the list and show "This insight no longer exists."
- Empty state: "No saved insights yet. Save an answer from a conversation to keep it here."

## 3. Opening one insight

- Load the full copy for that one insight only:
  `supabase.from('saved_insights').select('*').eq('id', id).single()`.
- Show answer_json read-only with the existing answer components (headline, details, caveats,
  chart, table, "How this was calculated"), also while its conversation still exists.
- Above it show: the dataset name, "Version N" (read
  `supabase.from('dataset_versions').select('version_no').eq('id', version_id)`; if no row
  comes back show "Version no longer available"), and "Saved on <created_at date>", so an
  older insight is not mistaken for today's data.
- Hide the rating control.
- Export button: show it only when analysis_run_id is not null (the export route answers 404
  otherwise) and the copy has a table or a single number (result.status is "ok" and
  result.display.table or result.display.kpi is set). It downloads
  GET /api/runs/{analysis_run_id}/export.csv as below.
- Link: when analysis_run_id is not null, "Open conversation" goes to the conversation
  conversation_id, scrolled to message message_id. When it is null show "Conversation
  deleted" (muted, no link).

## 4. CSV export on answers

- Show the Export button on every answer with result.status "ok" and either
  result.display.table or result.display.kpi (single-number answers now export one row).
- GET /api/runs/{analysis_run_id}/export.csv with the bearer token; save the response body
  as a file named from the Content-Disposition header. Do not parse or change the file. It
  starts with provenance lines, then an empty line, then the table.
- 404: show the response's error message (for example "This answer has no table to
  export."). 409: show "This table can no longer be rebuilt as shown." 503: show the message
  and retry after Retry-After seconds if the user clicks again.

## 5. Conversation delete warning

Before deleting a conversation, count the insights saved from it:

```ts
const { count } = await supabase.from('saved_insights')
  .select('id', { count: 'exact', head: true })
  .eq('answer_json->>conversation_id', conversationId)
  .not('analysis_run_id', 'is', null)
```

- count > 0: the confirm dialog says "Delete this conversation? Its N saved insight(s) will
  stay on your Insights page. Ratings on its answers will be removed."
- count 0: the existing confirm text.
- After the delete, refresh the insights list: those insights now show "Conversation
  deleted".

## Types

Replace src/lib/api/types.ts with the generated file exactly (do not edit it), and update
client.ts to use these types. New: CreateInsightRequest, UpdateInsightRequest,
InsightResponse, and the /api/insights and /api/insights/{insight_id} paths.
