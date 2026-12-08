import removeMd from 'remove-markdown';

/**
 * Convert Markdown to plain text
 * Uses remove-markdown library for proper Markdown parsing
 */
export function markdownToPlainText(markdown: string): string {
  if (!markdown) return '';

  const plainText = removeMd(markdown, {
    gfm: true,
    useImgAltText: true,
    stripListLeaders: true,
  });

  // Additional post-processing to remove GFM table separator lines (e.g. |---|)
  // that remove-markdown sometimes leaves behind.
  return plainText
    .replace(/\n\|?[\s|:-]+\|?\s*(?=\n|$)/g, '\n')
    .trim();
}

// Tables wider than this many columns get squeezed to a couple of characters per
// column on a phone screen; tables at or below it still read fine as tables.
const PORTRAIT_MAX_TABLE_COLUMNS = 3;

// GFM delimiter row: cells made of hyphens with optional alignment colons.
const TABLE_DELIMITER_PATTERN = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;

const CJK_PATTERN = /[\u3400-\u9fff]/;

const isTableRow = (line: string | undefined): boolean =>
  Boolean(line && line.trim() && line.includes('|'));

/** Split one table row into trimmed cells, honouring escaped `\|` pipes. */
const splitTableRow = (line: string): string[] => {
  const trimmed = line.trim();
  const body = trimmed.startsWith('|') ? trimmed.slice(1) : trimmed;
  const content = body.endsWith('|') && !body.endsWith('\\|') ? body.slice(0, -1) : body;
  const cells: string[] = [];
  let current = '';

  for (let index = 0; index < content.length; index += 1) {
    const char = content[index];
    if (char === '\\' && content[index + 1] === '|') {
      current += '|';
      index += 1;
    } else if (char === '|') {
      cells.push(current.trim());
      current = '';
    } else {
      current += char;
    }
  }

  cells.push(current.trim());
  return cells;
};

/** Locate a GFM table starting at `index`; returns its header cells and the line after its last row. */
const matchTable = (lines: string[], index: number): { headers: string[]; end: number } | null => {
  const headerLine = lines[index];
  const delimiterLine = lines[index + 1];
  if (
    headerLine === undefined
    || !headerLine.includes('|')
    || delimiterLine === undefined
    || !TABLE_DELIMITER_PATTERN.test(delimiterLine)
  ) {
    return null;
  }

  const headers = splitTableRow(headerLine);
  if (splitTableRow(delimiterLine).length !== headers.length) {
    return null;
  }

  let end = index + 2;
  while (end < lines.length && isTableRow(lines[end])) {
    end += 1;
  }

  return { headers, end };
};

/** Rewrite one wide table: each data row becomes a bold title plus "- header：value" bullets. */
const renderVerticalTable = (headers: string[], rows: string[][]): string => {
  const colon = CJK_PATTERN.test(headers.join()) ? '：' : ': ';

  return rows
    .map((cells) => {
      const [title, ...values] = cells;
      const heading = !title
        ? ''
        : /^\*\*.+\*\*$/.test(title) ? title : `**${title}**`;
      const items = values
        .map((value, valueIndex) => ({ label: headers[valueIndex + 1] || '', value }))
        .filter(({ label, value }) => label.length > 0 && value.length > 0)
        .map(({ label, value }) => `- ${label}${colon}${value}`);

      if (items.length === 0) {
        return heading;
      }
      return heading ? `${heading}\n\n${items.join('\n')}` : items.join('\n');
    })
    .filter(Boolean)
    .join('\n\n');
};

/**
 * Convert Markdown into a portrait-screen (phone / WeChat article) friendly variant.
 *
 * Only wide GFM tables (more than PORTRAIT_MAX_TABLE_COLUMNS columns) are rewritten:
 * each data row becomes a bold title taken from its first cell followed by one bullet
 * per remaining cell ("header：value"). Narrow tables and every other line are passed
 * through untouched, so the page itself keeps rendering the original report.
 */
export function markdownToPortrait(markdown: string): string {
  if (!markdown) return '';

  const lines = markdown.split('\n');
  const output: string[] = [];
  let index = 0;

  while (index < lines.length) {
    const table = matchTable(lines, index);
    if (!table) {
      output.push(lines[index]);
      index += 1;
      continue;
    }

    const { headers, end } = table;
    const rows = lines.slice(index + 2, end).map(splitTableRow);
    output.push(
      headers.length > PORTRAIT_MAX_TABLE_COLUMNS && rows.length > 0
        ? renderVerticalTable(headers, rows)
        : lines.slice(index, end).join('\n'),
    );
    index = end;
  }

  return output.join('\n');
}
