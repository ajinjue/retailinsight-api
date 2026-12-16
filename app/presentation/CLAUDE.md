# Presentation rules (how answers reach users)
- format.py is the only place that turns numbers and dates into text. It uses Babel with the
  business
  profile's locale (en-CA, fr-CA, en-US, en-GB) and currency, so output is identical on every
  OS. Never use
  Python's locale module or f-string formatting for values users or the LLM will see.
- Formatting rules: currency with 2 decimals; counts as integers with grouping; percentages
  and % change with
  1 decimal and a sign for changes; dates in the locale's medium format; no compact forms
  ("1.2M") in text,
  tables or KPI cards. Axis ticks are formatted by the frontend from the chart spec's locale
  and currency.
- None (from NaN or missing values) is displayed as a dash and never formatted as a number.
- Grounding exemptions are added only from saved draft text in result files, each with at
  least two near-miss tests that still fail.
- Tools stay locale-free: the presentation layer adds display strings to the result after the
  tool runs, so
  the answer key and the behaviour fingerprints never depend on locale.
- The LLM receives display strings and must reuse them verbatim; the grounding check compares
  the numbers in the
  answer with the display strings (parsed with the same locale). Example outputs for 1234.5
  CAD: en-CA $1,234.50;
  fr-CA 1 234,50 $ with no-break spaces (U+00A0) as separators; en-US CA$1,234.50. The parser
  must accept
  no-break and ordinary spaces alike, because the model may write either.
- A currency symbol written before the number that ends in a letter or a period gets a
  no-break space (FCFA, CHF, NGN, "Cg."), or grounding would read letters glued to digits.
  Grounding accepts only the business currency's own symbol or ISO code on an amount.
- The answer is structured: headline (<= 25 words), details (1-3 items, <= 40 words each),
  caveats (0-3 items,
  <= 25 words each), checked after parsing. On failure: regenerate once, telling Claude the
  failure kind and rejected words (as escaped data), then use the templated answer and set
  explanation_source = "template".
- sanitize.py runs on every AI-written field (answer, clarification question and options,
  unsupported reason and
  alternative): plain text only; HTML, Markdown links and images, and URLs are removed;
  control characters
  stripped; lengths capped.
- Streaming sends stage events (understanding, choosing, validating, calculating, explaining,
  checking), then one
  result or error event. Never stream AI text: it must pass grounding and sanitising first.
- CSV exports keep raw numbers (machine-readable) and neutralise text cells starting with =,
  +, -, @, tab or
  carriage return by prefixing a single quote.
