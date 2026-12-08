import { describe, expect, it } from 'vitest';
import { markdownToPlainText, markdownToPortrait } from '../markdown';

describe('markdownToPlainText', () => {
  it('removes markdown syntax from links, images, and headings', () => {
    expect(
      markdownToPlainText('![logo](https://example.com/logo.png)\n[OpenAI](https://openai.com)\n# Title')
    ).toBe('logo\nOpenAI\nTitle');
  });

  it('removes common formatting markers while keeping readable content', () => {
    expect(
      markdownToPlainText('**Bold**\n> Quote\n1. Ordered item\n- Bullet item\n`inline code`')
    ).toBe('Bold\nQuote\nOrdered item\nBullet item\ninline code');
  });

  it('preserves underscores in variable names and identifiers', () => {
    // Underscore-separated words like variable names should NOT be treated as italic
    expect(markdownToPlainText('stock_code')).toBe('stock_code');
    expect(markdownToPlainText('user_name')).toBe('user_name');
    expect(markdownToPlainText('api_key_v2')).toBe('api_key_v2');
  });

  it('handles asterisk emphasis correctly', () => {
    // Single asterisk for italic
    expect(markdownToPlainText('*italic text*')).toBe('italic text');
    // Double asterisk for bold
    expect(markdownToPlainText('**bold text**')).toBe('bold text');
    // Combined emphasis
    expect(markdownToPlainText('***bold italic***')).toBe('bold italic');
  });

  it('handles underscore emphasis correctly when used as actual Markdown', () => {
    // Underscore emphasis only works at word boundaries or with whitespace
    expect(markdownToPlainText('_italic text_')).toBe('italic text');
    expect(markdownToPlainText('__bold text__')).toBe('bold text');
  });

  it('handles fenced code blocks', () => {
    expect(
      markdownToPlainText('```python\nprint("hello")\n```')
    ).toBe('print("hello")');
    expect(
      markdownToPlainText('```\nmulti\nline\ncode\n```')
    ).toBe('multi\nline\ncode');
  });

  it('handles tables with various content', () => {
    const input = `| Header | Value |
|--------|-------|
| cell1  | cell2 |
| **bold** | *italic* |`;
    const result = markdownToPlainText(input);
    expect(result).toContain('Header');
    expect(result).toContain('Value');
    expect(result).toContain('cell1');
    expect(result).toContain('cell2');
    expect(result).toContain('bold');
    expect(result).toContain('italic');
  });

  it('handles mixed content with headings, lists, and code', () => {
    const input = `# Main Title

## Section

Some text with **bold** and *italic*.

- Item 1
- Item 2

\`\`\`js
const x = 1;
\`\`\`

More text.`;
    const result = markdownToPlainText(input);
    expect(result).toContain('Main Title');
    expect(result).toContain('Section');
    expect(result).toContain('Some text with bold and italic');
    expect(result).toContain('Item 1');
    expect(result).toContain('Item 2');
    expect(result).toContain('const x = 1');
  });

  it('handles strikethrough in GFM', () => {
    expect(markdownToPlainText('~~deleted~~')).toBe('deleted');
  });

  it('handles blockquotes', () => {
    expect(markdownToPlainText('> This is a quote')).toBe('This is a quote');
    expect(markdownToPlainText('> Multi\n> line\n> quote')).toBe('Multi\nline\nquote');
  });

  it('returns empty string for empty or null input', () => {
    expect(markdownToPlainText('')).toBe('');
    expect(markdownToPlainText(null as unknown as string)).toBe('');
  });
});

describe('markdownToPortrait', () => {
  it('rewrites wide tables into a bold row title followed by "header：value" bullets', () => {
    const input = [
      '> 今日是典型的普涨式风险偏好释放日',
      '',
      '### 二、指数结构',
      '',
      '| 指数 | 最新 | 涨跌幅 | 开盘 | 最高 | 最低 | 振幅 | 成交额(亿) |',
      '|------|------|--------|------|------|------|------|------------|',
      '| 上证指数 | 3639.59 | 🟢 +1.08% | 3600.10 | 3644.41 | 3583.17 | 1.70% | 7431 |',
      '| 上证50 | 2820.38 | 🔴 -0.06% | 2822.20 | 2830.24 | 2802.36 | 0.99% | 1205 |',
      '',
      '- 权重搭台不力、成长唱戏凶猛',
    ].join('\n');

    expect(markdownToPortrait(input)).toBe([
      '> 今日是典型的普涨式风险偏好释放日',
      '',
      '### 二、指数结构',
      '',
      '**上证指数**',
      '',
      '- 最新：3639.59',
      '- 涨跌幅：🟢 +1.08%',
      '- 开盘：3600.10',
      '- 最高：3644.41',
      '- 最低：3583.17',
      '- 振幅：1.70%',
      '- 成交额(亿)：7431',
      '',
      '**上证50**',
      '',
      '- 最新：2820.38',
      '- 涨跌幅：🔴 -0.06%',
      '- 开盘：2822.20',
      '- 最高：2830.24',
      '- 最低：2802.36',
      '- 振幅：0.99%',
      '- 成交额(亿)：1205',
      '',
      '- 权重搭台不力、成长唱戏凶猛',
    ].join('\n'));
  });

  it('keeps tables that already fit a narrow screen unchanged', () => {
    const narrowTables = [
      '| 指标 | 数值 | 观察 |',
      '|------|------|------|',
      '| 上涨/下跌/平盘 | 5234 / 312 / 32 | 上涨占比(不含平盘) 94.4% |',
      '',
      '| 排名 | 行业板块 | 涨跌幅 |',
      '|------|----------|--------|',
      '| 1 | 渔业 | +6.60% |',
      '',
      '| 两列 | 也保留 |',
      '|------|--------|',
      '| a | b |',
    ].join('\n');

    expect(markdownToPortrait(narrowTables)).toBe(narrowTables);
  });

  it('passes through non-table content, including pipes outside a table', () => {
    const input = [
      '## 一、盘面总览',
      '',
      '正文里的 `a|b` 与 a \\| b 不是表格。',
      '',
      '---',
      '',
      '```sh',
      'cat notes.md | grep 复盘',
      '```',
      '',
      '| 只有表头 | 没有 | 分隔行 |',
      '下一行是普通正文',
    ].join('\n');

    expect(markdownToPortrait(input)).toBe(input);
  });

  it('handles a wide table at the very end of the input without a trailing newline', () => {
    const input = '| 指数 | 最新 | 涨跌幅 | 开盘 |\n|------|------|--------|------|\n| 深证成指 | 10768.18 | +1.59% | 10590.28 |';

    expect(markdownToPortrait(input)).toBe(
      '**深证成指**\n\n- 最新：10768.18\n- 涨跌幅：+1.59%\n- 开盘：10590.28',
    );
  });

  it('keeps a wide table that has a header but no data rows', () => {
    const input = '| 指数 | 最新 | 涨跌幅 | 开盘 |\n|------|------|--------|------|';

    expect(markdownToPortrait(input)).toBe(input);
  });

  it('uses an ASCII colon for non-CJK headers', () => {
    const input = '| Index | Last | Change | Open |\n|-------|------|--------|------|\n| SSE | 3639.59 | +1.08% | 3600.10 |';

    expect(markdownToPortrait(input)).toBe(
      '**SSE**\n\n- Last: 3639.59\n- Change: +1.08%\n- Open: 3600.10',
    );
  });

  it('unescapes pipes, skips empty cells and tolerates rows with missing cells', () => {
    const input = [
      '| 指数 | 备注 | 最新 | 涨跌幅 | 开盘 |',
      '| :--- | :---: | ---: | --- | --- |',
      '| **上证指数** | 沪 \\| 深 | 3639.59 | | 3600.10 |',
      '| 创业板指 | | 2335.84 | +1.51% |',
    ].join('\n');

    expect(markdownToPortrait(input)).toBe([
      '**上证指数**',
      '',
      '- 备注：沪 | 深',
      '- 最新：3639.59',
      '- 开盘：3600.10',
      '',
      '**创业板指**',
      '',
      '- 最新：2335.84',
      '- 涨跌幅：+1.51%',
    ].join('\n'));
  });

  it('returns empty string for empty or null input', () => {
    expect(markdownToPortrait('')).toBe('');
    expect(markdownToPortrait(null as unknown as string)).toBe('');
  });
});
