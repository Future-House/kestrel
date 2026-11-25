/** Safe, zero-dependency Markdown renderer for assistant messages (never interprets raw HTML). */
import { Fragment, type ReactNode } from 'react';

type Align = 'left' | 'center' | 'right' | undefined;

type Block =
  | { type: 'heading'; level: 1 | 2 | 3 | 4 | 5 | 6; text: string }
  | { type: 'code'; lang: string; code: string }
  | { type: 'hr' }
  | { type: 'blockquote'; blocks: Block[] }
  | { type: 'table'; headers: string[]; aligns: Align[]; rows: string[][] }
  | { type: 'list'; ordered: boolean; start: number; items: ListItem[] }
  | { type: 'paragraph'; lines: string[] };

interface ListItem {
  lead: string[];
  children: Block[];
}

const FENCE_OPEN = /^ {0,3}(`{3,}|~{3,})([^\n]*)$/;
const HEADING = /^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*#*[ \t]*$/;
const HR = /^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$/;
const BLOCKQUOTE = /^ {0,3}>[ \t]?(.*)$/;
const UL_ITEM = /^([ \t]*)([-*+])[ \t]+(.*)$/;
const OL_ITEM = /^([ \t]*)(\d+)[.)][ \t]+(.*)$/;
const TABLE_SEP = /^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)*\|?[ \t]*$/;

function indentOf(s: string): number {
  let n = 0;
  for (const ch of s) n += ch === '\t' ? 2 : 1;
  return n;
}

function splitTableRow(line: string): string[] {
  const trimmed = line.trim();
  const inner = trimmed.replace(/^\|/, '').replace(/\|$/, '');
  const cells: string[] = [];
  let cur = '';
  let inCode = false;
  let ticks = 0;
  for (let i = 0; i < inner.length; i++) {
    const ch = inner[i];
    if (ch === '\\' && !inCode && inner[i + 1] === '|') {
      cur += '|';
      i++;
      continue;
    }
    if (ch === '`') {
      let run = 1;
      while (inner[i + run] === '`') run++;
      if (!inCode) {
        inCode = true;
        ticks = run;
      } else if (run === ticks) {
        inCode = false;
        ticks = 0;
      }
      cur += inner.slice(i, i + run);
      i += run - 1;
      continue;
    }
    if (ch === '|' && !inCode) {
      cells.push(cur.trim());
      cur = '';
      continue;
    }
    cur += ch ?? '';
  }
  cells.push(cur.trim());
  return cells;
}

function parseAligns(line: string): Align[] {
  return splitTableRow(line).map(cell => {
    const c = cell.trim();
    const left = c.startsWith(':');
    const right = c.endsWith(':');
    if (left && right) return 'center';
    if (right) return 'right';
    if (left) return 'left';
    return undefined;
  });
}

function isTableStart(lines: string[], idx: number): boolean {
  const header = lines[idx];
  const sep = lines[idx + 1];
  if (header === undefined || sep === undefined) return false;
  if (!header.includes('|') || !TABLE_SEP.test(sep)) return false;
  if (!sep.includes('|') && !header.trim().startsWith('|')) return false;
  return splitTableRow(header).length === splitTableRow(sep).length;
}

function matchList(
  line: string
): { ordered: boolean; indent: number; start: number; text: string } | null {
  const ul = UL_ITEM.exec(line);
  if (ul) {
    return { ordered: false, indent: indentOf(ul[1] ?? ''), start: 1, text: ul[3] ?? '' };
  }
  const ol = OL_ITEM.exec(line);
  if (ol) {
    return {
      ordered: true,
      indent: indentOf(ol[1] ?? ''),
      start: Number(ol[2] ?? '1'),
      text: ol[3] ?? '',
    };
  }
  return null;
}

function isBlockStart(lines: string[], idx: number): boolean {
  const line = lines[idx];
  if (line === undefined || !line.trim()) return true;
  if (FENCE_OPEN.test(line) || HEADING.test(line) || HR.test(line) || BLOCKQUOTE.test(line)) {
    return true;
  }
  if (matchList(line) !== null) return true;
  return isTableStart(lines, idx);
}

function stripIndent(line: string, count: number): string {
  let removed = 0;
  let i = 0;
  while (i < line.length && removed < count) {
    if (line[i] === ' ') {
      removed += 1;
      i += 1;
    } else if (line[i] === '\t') {
      removed += 2;
      i += 1;
    } else {
      break;
    }
  }
  return line.slice(i);
}

function parseBlocks(text: string): Block[] {
  const lines = text.replace(/\r\n?/g, '\n').split('\n');
  const blocks: Block[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i] ?? '';
    if (!line.trim()) {
      i++;
      continue;
    }

    const fence = FENCE_OPEN.exec(line);
    if (fence) {
      const marker = fence[1] ?? '```';
      const ch = marker[0] ?? '`';
      const lang = (fence[2] ?? '').trim();
      const closeRe = new RegExp(`^ {0,3}${ch}{${marker.length},}[ \\t]*$`);
      const codeLines: string[] = [];
      i++;
      while (i < lines.length) {
        const cur = lines[i] ?? '';
        if (closeRe.test(cur)) break;
        codeLines.push(cur);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push({ type: 'code', lang, code: codeLines.join('\n') });
      continue;
    }

    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({
        type: 'heading',
        level: (heading[1] ?? '#').length as 1 | 2 | 3 | 4 | 5 | 6,
        text: heading[2] ?? '',
      });
      i++;
      continue;
    }

    if (HR.test(line)) {
      blocks.push({ type: 'hr' });
      i++;
      continue;
    }

    if (BLOCKQUOTE.test(line)) {
      const inner: string[] = [];
      while (i < lines.length) {
        const m = BLOCKQUOTE.exec(lines[i] ?? '');
        if (!m) break;
        inner.push(m[1] ?? '');
        i++;
      }
      blocks.push({ type: 'blockquote', blocks: parseBlocks(inner.join('\n')) });
      continue;
    }

    if (isTableStart(lines, i)) {
      const headers = splitTableRow(line);
      const aligns = parseAligns(lines[i + 1] ?? '');
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length) {
        const cur = lines[i] ?? '';
        if (!cur.trim() || !cur.includes('|') || FENCE_OPEN.test(cur) || HEADING.test(cur)) {
          break;
        }
        const cells = splitTableRow(cur);
        while (cells.length < headers.length) cells.push('');
        rows.push(cells.slice(0, headers.length));
        i++;
      }
      blocks.push({ type: 'table', headers, aligns, rows });
      continue;
    }

    const listStart = matchList(line);
    if (listStart) {
      const { ordered, indent: baseIndent, start } = listStart;
      const items: ListItem[] = [];
      while (i < lines.length) {
        const itemMatch = matchList(lines[i] ?? '');
        if (!itemMatch || itemMatch.ordered !== ordered || itemMatch.indent !== baseIndent) {
          break;
        }
        const lead = [itemMatch.text];
        const subLines: string[] = [];
        i++;
        let sawBlank = false;
        while (i < lines.length) {
          const cur = lines[i] ?? '';
          if (!cur.trim()) {
            let look = i;
            while (look < lines.length && !(lines[look] ?? '').trim()) look++;
            if (look >= lines.length) {
              i = look;
              break;
            }
            const nextLine = lines[look] ?? '';
            const nextMatch = matchList(nextLine);
            const nextIndent = indentOf(/^[ \t]*/.exec(nextLine)?.[0] ?? '');
            if (nextIndent > baseIndent) {
              sawBlank = true;
              subLines.push('');
              i++;
              continue;
            }
            if (nextMatch && nextMatch.ordered === ordered && nextMatch.indent === baseIndent) {
              i = look;
              break;
            }
            i = look;
            break;
          }
          const curMatch = matchList(cur);
          const curIndent = indentOf(/^[ \t]*/.exec(cur)?.[0] ?? '');
          if (curMatch && curMatch.indent <= baseIndent) break;
          if (curIndent > baseIndent) {
            const stripped = stripIndent(cur, Math.min(curIndent, baseIndent + 2));
            if (
              !sawBlank &&
              subLines.length === 0 &&
              matchList(stripped) === null &&
              !FENCE_OPEN.test(stripped) &&
              !BLOCKQUOTE.test(stripped)
            ) {
              lead.push(stripped.trim());
            } else {
              subLines.push(stripped);
            }
            i++;
            continue;
          }
          if (isBlockStart(lines, i)) break;
          lead.push(cur.trim());
          i++;
        }
        items.push({
          lead,
          children: subLines.length ? parseBlocks(subLines.join('\n')) : [],
        });
      }
      blocks.push({ type: 'list', ordered, start, items });
      continue;
    }

    const paraLines: string[] = [line];
    i++;
    while (i < lines.length && !isBlockStart(lines, i)) {
      paraLines.push(lines[i] ?? '');
      i++;
    }
    blocks.push({ type: 'paragraph', lines: paraLines });
  }

  return blocks;
}

const WORD_CHAR = /[A-Za-z0-9]/;
const ESCAPABLE = new Set('\\`*_{}[]()#+-.!|>~');

function safeHref(raw: string): { href: string; external: boolean } | null {
  const url = raw.trim();
  if (!url) return null;
  if (url.startsWith('#/')) return { href: url, external: false };
  try {
    const parsed = new URL(url);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return { href: parsed.href, external: true };
    }
    if (parsed.protocol === 'mailto:') {
      return { href: parsed.href, external: false };
    }
  } catch {
    return null;
  }
  return null;
}

function findLinkClose(
  text: string,
  openBracket: number
): { label: string; url: string; end: number } | null {
  let depth = 0;
  let closeBracket = -1;
  for (let i = openBracket; i < text.length; i++) {
    if (text[i] === '\\' && i + 1 < text.length) {
      i++;
      continue;
    }
    if (text[i] === '[') depth++;
    else if (text[i] === ']') {
      depth--;
      if (depth === 0) {
        closeBracket = i;
        break;
      }
    }
  }
  if (closeBracket < 0 || text[closeBracket + 1] !== '(') return null;
  let parenDepth = 0;
  let closeParen = -1;
  for (let i = closeBracket + 1; i < text.length; i++) {
    if (text[i] === '\\' && i + 1 < text.length) {
      i++;
      continue;
    }
    if (text[i] === '(') parenDepth++;
    else if (text[i] === ')') {
      parenDepth--;
      if (parenDepth === 0) {
        closeParen = i;
        break;
      }
    }
  }
  if (closeParen < 0) return null;
  const label = text.slice(openBracket + 1, closeBracket);
  const rawDest = text.slice(closeBracket + 2, closeParen).trim();
  const dest = rawDest.startsWith('<')
    ? rawDest.slice(1, rawDest.indexOf('>') > 0 ? rawDest.indexOf('>') : rawDest.length)
    : (rawDest.split(/\s+/)[0] ?? '');
  return { label, url: dest, end: closeParen + 1 };
}

function findDelimClose(text: string, start: number, delim: string, wordBoundary: boolean): number {
  let pos = start;
  while (pos < text.length) {
    if (text[pos] === '\\' && pos + 1 < text.length) {
      pos += 2;
      continue;
    }
    if (text[pos] === '`') {
      let run = 1;
      while (text[pos + run] === '`') run++;
      const close = text.indexOf('`'.repeat(run), pos + run);
      if (close >= 0) {
        pos = close + run;
        continue;
      }
    }
    if (text.startsWith(delim, pos)) {
      const prev = text[pos - 1];
      const next = text[pos + delim.length];
      const prevOk = prev !== undefined && !/\s/.test(prev);
      const boundaryOk = !wordBoundary || next === undefined || !WORD_CHAR.test(next);
      // Avoid matching the start of a longer run of the same char so nested * inside ** closes cleanly.
      const notLonger =
        delim.length === 1
          ? next !== delim && prev !== delim
          : delim.length === 2 && delim[0] === delim[1]
            ? next !== delim[0]
            : true;
      if (prevOk && boundaryOk && notLonger) return pos;
    }
    pos++;
  }
  return -1;
}

const DELIMS: {
  delim: string;
  wordBoundary: boolean;
  tag: 'strong-em' | 'strong' | 'em' | 'del';
}[] = [
  { delim: '***', wordBoundary: false, tag: 'strong-em' },
  { delim: '___', wordBoundary: true, tag: 'strong-em' },
  { delim: '**', wordBoundary: false, tag: 'strong' },
  { delim: '__', wordBoundary: true, tag: 'strong' },
  { delim: '~~', wordBoundary: false, tag: 'del' },
  { delim: '*', wordBoundary: false, tag: 'em' },
  { delim: '_', wordBoundary: true, tag: 'em' },
];

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const out: ReactNode[] = [];
  let buf = '';
  let i = 0;
  let k = 0;

  const flush = () => {
    if (buf) {
      out.push(buf);
      buf = '';
    }
  };

  while (i < text.length) {
    const ch = text[i] ?? '';

    // Escaped punctuation
    const escaped = text[i + 1];
    if (ch === '\\' && escaped !== undefined && ESCAPABLE.has(escaped)) {
      buf += escaped;
      i += 2;
      continue;
    }

    // Inline code span
    if (ch === '`') {
      let run = 1;
      while (text[i + run] === '`') run++;
      const delim = '`'.repeat(run);
      const close = text.indexOf(delim, i + run);
      if (close >= 0) {
        flush();
        let code = text.slice(i + run, close);
        if (
          code.length >= 2 &&
          code.startsWith(' ') &&
          code.endsWith(' ') &&
          code.trim().length > 0
        ) {
          code = code.slice(1, -1);
        }
        out.push(
          <code
            key={`${keyPrefix}-c${k++}`}
            className="rounded bg-muted px-1 py-0.5 font-mono text-xs break-words"
          >
            {code}
          </code>
        );
        i = close + run;
        continue;
      }
      buf += delim;
      i += run;
      continue;
    }

    // Never turn Markdown image syntax ![alt](url) into <img>
    if (ch === '!' && text[i + 1] === '[') {
      const img = findLinkClose(text, i + 1);
      if (img) {
        buf += text.slice(i, img.end);
        i = img.end;
        continue;
      }
    }

    // Links: [label](url)
    if (ch === '[') {
      const link = findLinkClose(text, i);
      if (link) {
        const safe = safeHref(link.url);
        flush();
        if (safe) {
          out.push(
            <a
              key={`${keyPrefix}-a${k++}`}
              href={safe.href}
              className="underline underline-offset-2"
              {...(safe.external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}
            >
              {renderInline(link.label, `${keyPrefix}-l${k}`)}
            </a>
          );
        } else {
          out.push(...renderInline(link.label, `${keyPrefix}-l${k++}`));
        }
        i = link.end;
        continue;
      }
    }

    // Autolinks: https://... or http://...
    const prevChar = text[i - 1];
    if (
      (text.startsWith('https://', i) || text.startsWith('http://', i)) &&
      (prevChar === undefined || !WORD_CHAR.test(prevChar))
    ) {
      let end = i;
      while (end < text.length && !/[\s<>]/.test(text[end] ?? '')) end++;
      while (end > i && /[.,;:!?]/.test(text[end - 1] ?? '')) end--;
      while (end > i && text[end - 1] === ')') {
        const slice = text.slice(i, end);
        const opens = (slice.match(/\(/g) ?? []).length;
        const closes = (slice.match(/\)/g) ?? []).length;
        if (closes > opens) end--;
        else break;
      }
      const rawUrl = text.slice(i, end);
      const safe = safeHref(rawUrl);
      if (safe) {
        flush();
        out.push(
          <a
            key={`${keyPrefix}-u${k++}`}
            href={safe.href}
            target="_blank"
            rel="noopener noreferrer"
            className="break-all underline underline-offset-2"
          >
            {rawUrl}
          </a>
        );
        i = end;
        continue;
      }
    }

    // Delimited emphasis / strong / strikethrough
    let matched = false;
    for (const d of DELIMS) {
      if (!text.startsWith(d.delim, i)) continue;
      const next = text[i + d.delim.length];
      if (d.wordBoundary && prevChar !== undefined && WORD_CHAR.test(prevChar)) continue;
      if (next === undefined || /\s/.test(next)) continue;
      if (d.delim.length === 1 && next === d.delim) continue;
      const close = findDelimClose(text, i + d.delim.length, d.delim, d.wordBoundary);
      if (close > i + d.delim.length) {
        flush();
        const inner = renderInline(text.slice(i + d.delim.length, close), `${keyPrefix}-e${k}`);
        const key = `${keyPrefix}-d${k++}`;
        if (d.tag === 'strong-em') {
          out.push(
            <strong key={key} className="font-semibold">
              <em className="italic">{inner}</em>
            </strong>
          );
        } else if (d.tag === 'strong') {
          out.push(
            <strong key={key} className="font-semibold">
              {inner}
            </strong>
          );
        } else if (d.tag === 'em') {
          out.push(
            <em key={key} className="italic">
              {inner}
            </em>
          );
        } else {
          out.push(
            <del key={key} className="line-through">
              {inner}
            </del>
          );
        }
        i = close + d.delim.length;
        matched = true;
        break;
      }
    }
    if (matched) continue;

    buf += ch;
    i++;
  }

  flush();
  return out;
}

function renderLines(lines: string[], keyPrefix: string): ReactNode[] {
  return lines.map((line, idx) => (
    <Fragment key={`${keyPrefix}-ln${idx}`}>
      {idx > 0 ? <br /> : null}
      {renderInline(line, `${keyPrefix}-i${idx}`)}
    </Fragment>
  ));
}

const ALIGN_CLASS: Record<NonNullable<Align>, string> = {
  left: 'text-left',
  center: 'text-center',
  right: 'text-right',
};

function alignClass(align: Align): string {
  return align ? ALIGN_CLASS[align] : 'text-left';
}

function renderBlocks(blocks: Block[], keyPrefix: string): ReactNode[] {
  return blocks.map((b, idx) => {
    const key = `${keyPrefix}-b${idx}`;
    switch (b.type) {
      case 'heading': {
        const content = renderInline(b.text, key);
        if (b.level === 1) {
          return (
            <h1 key={key} className="text-base leading-snug font-bold">
              {content}
            </h1>
          );
        }
        if (b.level === 2) {
          return (
            <h2 key={key} className="text-sm leading-snug font-bold">
              {content}
            </h2>
          );
        }
        if (b.level === 3) {
          return (
            <h3 key={key} className="text-sm leading-snug font-semibold">
              {content}
            </h3>
          );
        }
        if (b.level === 4) {
          return (
            <h4 key={key} className="text-xs font-semibold tracking-wide text-muted-foreground">
              {content}
            </h4>
          );
        }
        if (b.level === 5) {
          return (
            <h5 key={key} className="text-xs font-semibold text-muted-foreground">
              {content}
            </h5>
          );
        }
        return (
          <h6 key={key} className="text-xs font-medium text-muted-foreground">
            {content}
          </h6>
        );
      }
      case 'code':
        return (
          <pre
            key={key}
            data-lang={b.lang || undefined}
            className="overflow-x-auto rounded-md border bg-muted/60 p-2 font-mono text-xs leading-relaxed"
          >
            <code className="whitespace-pre">{b.code}</code>
          </pre>
        );
      case 'hr':
        return <hr key={key} className="border-border" />;
      case 'blockquote':
        return (
          <blockquote
            key={key}
            className="my-0 space-y-1 border-l-2 border-muted-foreground/40 pl-3 text-muted-foreground not-italic"
          >
            {renderBlocks(b.blocks, key)}
          </blockquote>
        );
      case 'table':
        return (
          <div key={key} className="overflow-x-auto">
            <table className="w-full border-collapse text-xs">
              <thead>
                <tr className="border-b border-border">
                  {b.headers.map((h, ci) => (
                    <th
                      key={`${key}-h${ci}`}
                      className={`px-2 py-1 font-semibold ${alignClass(b.aligns[ci])}`}
                    >
                      {renderInline(h, `${key}-h${ci}`)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {b.rows.map((row, ri) => (
                  <tr key={`${key}-r${ri}`} className="border-b border-border/60 last:border-b-0">
                    {row.map((cell, ci) => (
                      <td
                        key={`${key}-r${ri}-c${ci}`}
                        className={`px-2 py-1 align-top ${alignClass(b.aligns[ci])}`}
                      >
                        {renderInline(cell, `${key}-r${ri}-c${ci}`)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
      case 'list': {
        const Tag = b.ordered ? 'ol' : 'ul';
        return (
          <Tag
            key={key}
            start={b.ordered && b.start !== 1 ? b.start : undefined}
            className={`${b.ordered ? 'list-decimal' : 'list-disc'} space-y-1 pl-5`}
          >
            {b.items.map((item, li) => (
              <li key={`${key}-li${li}`} className="space-y-1">
                <span>{renderLines(item.lead, `${key}-li${li}`)}</span>
                {item.children.length ? renderBlocks(item.children, `${key}-li${li}-c`) : null}
              </li>
            ))}
          </Tag>
        );
      }
      case 'paragraph':
        return (
          <p key={key} className="text-sm leading-relaxed">
            {renderLines(b.lines, key)}
          </p>
        );
    }
  });
}

export function Markdown({ text }: { text: string }) {
  const blocks = parseBlocks(text);
  return (
    <div className="space-y-2 text-sm leading-relaxed break-words">
      {renderBlocks(blocks, 'md')}
    </div>
  );
}
