# LLM Workarounds

Workarounds for LLM quirks when interacting with LibreOffice tools.

## Calc: CSV delimiter handling

LLMs are inconsistent with CSV delimiters. Since Calc uses semicolons (`;`) for formula arguments, models often use them for CSV data too.

**Workaround**: `calc_import_csv` auto-detects the delimiter from the first line. If that has both semicolons and commas (`01.12.2026;Rent;-1.200,50`), it takes `;` when that splits every row into the same number of columns.

## Calc: semicolon splitting in range writes

Models often send `"Name;Age;Salary"` instead of `["Name", "Age", "Salary"]` to `calc_write_formula`.

**Workaround**: The parser detects raw semicolon-separated strings (skipping formulas starting with `=`) and splits them using `csv.reader` with quote awareness.

## Calc: formula-safe JSON normalization

Models use semicolons inside JSON arrays (e.g. `["A"; "B"]`). A blind `replace(";", ",")` would break formulas that need semicolons.

**Workaround**: Regex replaces semicolons only outside double quotes: `re.sub(r';(?=(?:[^"]*"[^"]*")*[^"]*$)', ',', s)`.

## Calc: formula syntax in prompts

LibreOffice requires semicolons as formula argument separators. Wrong: `=SUM(A1,A10)`.

**Workaround**: System prompt includes explicit rules:
- "FORMULA SYNTAX: LibreOffice uses semicolon (;) as the formula argument separator"
- "CSV DATA: Use comma (,) for calc_import_csv"

## Defensive parameter handling

Models sometimes pass range names as lists or wrap them in extra quotes.

**Workaround**: Tool dispatchers check if `range_name` is a list or string and loop automatically rather than crashing.

