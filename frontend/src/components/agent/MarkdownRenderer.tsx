import { Fragment, useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";
import { cn } from "@/utils/cn";

function renderInline(text: string): ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`|\*[^*\n]+\*)/g);
  return parts.map((seg, i) => {
    if (seg.startsWith("**") && seg.endsWith("**") && seg.length > 4) {
      return (
        <strong key={i} className="font-semibold text-ink">
          {seg.slice(2, -2)}
        </strong>
      );
    }
    if (seg.startsWith("`") && seg.endsWith("`") && seg.length > 2) {
      return (
        <code
          key={i}
          className="rounded border border-line/60 bg-canvas px-1.5 py-0.5 font-mono text-[11.5px] text-accent-soft"
        >
          {seg.slice(1, -1)}
        </code>
      );
    }
    if (seg.startsWith("*") && seg.endsWith("*") && seg.length > 2 && !seg.startsWith("**")) {
      return (
        <em key={i} className="italic text-ink/90">
          {seg.slice(1, -1)}
        </em>
      );
    }
    return <Fragment key={i}>{seg}</Fragment>;
  });
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    void navigator.clipboard
      ?.writeText(code)
      .then(() => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1500);
      })
      .catch(() => undefined);
  };

  return (
    <div className="overflow-hidden rounded-md border border-line bg-canvas">
      <div className="flex items-center justify-between border-b border-line/70 bg-elevated/50 px-2.5 py-1 text-[10.5px] text-muted">
        <span className="font-mono uppercase tracking-wide">{lang || "code"}</span>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10.5px] text-muted transition-colors hover:bg-hover hover:text-ink"
        >
          {copied ? <Check className="h-3 w-3 text-up" /> : <Copy className="h-3 w-3" />}
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      <pre className="overflow-x-auto p-2.5 font-mono text-[11.5px] leading-relaxed text-ink">
        {code}
      </pre>
    </div>
  );
}

function parseTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((c) => c.trim());
}

function isSeparatorLine(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes("-") || !trimmed.includes("|")) return false;
  const cells = parseTableRow(trimmed);
  return cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c));
}

function looksNumericCell(raw: string): boolean {
  const plain = raw.replace(/\*\*/g, "").replace(/`/g, "").trim();
  if (!plain || plain === "--") return false;
  return /^[+-]?[\d,]+(\.\d+)?(%|x|U|USDT|B|K|M|天|折|笔|h)?(\s*\/\s*.*)?$/i.test(plain);
}

function renderTextSegment(segment: string, keyPrefix: string): ReactNode[] {
  const lines = segment.split("\n");
  const out: ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      out.push(<div key={`${keyPrefix}-sp-${i}`} className="h-1.5" />);
      i += 1;
      continue;
    }

    // GFM 表格块解析
    if (trimmed.includes("|") && i + 1 < lines.length && isSeparatorLine(lines[i + 1])) {
      const headers = parseTableRow(trimmed);
      const sepCells = parseTableRow(lines[i + 1]);
      const aligns = sepCells.map((cell) => {
        if (cell.startsWith(":") && cell.endsWith(":")) return "center";
        if (cell.endsWith(":")) return "right";
        return "left";
      });
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length) {
        const rowLine = lines[i].trim();
        if (!rowLine || !rowLine.includes("|")) break;
        bodyRows.push(parseTableRow(rowLine));
        i += 1;
      }

      const numericCols = headers.map((_, colIdx) => {
        const samples = bodyRows.map((r) => r[colIdx] ?? "").filter(Boolean);
        if (!samples.length) return false;
        const numHits = samples.filter(looksNumericCell).length;
        return numHits / samples.length >= 0.6;
      });

      out.push(
        <div
          key={`${keyPrefix}-tbl-${i}`}
          className="my-1.5 overflow-x-auto rounded-md border border-line bg-canvas/60"
        >
          <table className="w-full border-collapse text-left text-[12px]">
            <thead className="border-b border-line bg-elevated/80 text-muted">
              <tr>
                {headers.map((h, ci) => (
                  <th
                    key={ci}
                    className={cn(
                      "whitespace-nowrap px-3 py-1.5 font-medium",
                      aligns[ci] === "right" || numericCols[ci]
                        ? "text-right"
                        : aligns[ci] === "center"
                          ? "text-center"
                          : "text-left"
                    )}
                  >
                    {renderInline(h)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-line-subtle">
              {bodyRows.map((row, ri) => (
                <tr key={ri} className="hover:bg-hover/40">
                  {headers.map((_, ci) => {
                    const cellVal = row[ci] ?? "";
                    const isNum = numericCols[ci] || aligns[ci] === "right";
                    return (
                      <td
                        key={ci}
                        className={cn(
                          "px-3 py-1.5 align-top text-ink/95",
                          isNum && "num whitespace-nowrap text-right",
                          aligns[ci] === "center" && "text-center"
                        )}
                      >
                        {renderInline(cellVal)}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    if (/^---+$/.test(trimmed) || /^\*\*\*+$/.test(trimmed)) {
      out.push(<hr key={`${keyPrefix}-hr-${i}`} className="my-2 border-line/70" />);
      i += 1;
      continue;
    }

    if (trimmed.startsWith("> ")) {
      out.push(
        <blockquote
          key={`${keyPrefix}-bq-${i}`}
          className="border-l-2 border-accent/60 bg-accent/5 px-2.5 py-1 text-muted"
        >
          {renderInline(trimmed.slice(2))}
        </blockquote>
      );
      i += 1;
      continue;
    }

    if (trimmed.startsWith("### ")) {
      out.push(
        <div key={`${keyPrefix}-h3-${i}`} className="pt-1.5 text-[12.5px] font-semibold text-accent-soft">
          {renderInline(trimmed.slice(4))}
        </div>
      );
      i += 1;
      continue;
    }
    if (trimmed.startsWith("## ")) {
      out.push(
        <div key={`${keyPrefix}-h2-${i}`} className="pt-2 text-[13.5px] font-semibold text-ink">
          {renderInline(trimmed.slice(3))}
        </div>
      );
      i += 1;
      continue;
    }
    if (trimmed.startsWith("# ")) {
      out.push(
        <div key={`${keyPrefix}-h1-${i}`} className="pt-2 text-[14.5px] font-semibold text-ink">
          {renderInline(trimmed.slice(2))}
        </div>
      );
      i += 1;
      continue;
    }

    if (/^[-*]\s+/.test(trimmed)) {
      out.push(
        <div key={`${keyPrefix}-ul-${i}`} className="flex gap-2 pl-1">
          <span className="mt-0.5 text-muted">•</span>
          <div className="min-w-0 flex-1">{renderInline(trimmed.replace(/^[-*]\s+/, ""))}</div>
        </div>
      );
      i += 1;
      continue;
    }

    const olMatch = trimmed.match(/^(\d+\.)\s+(.*)$/);
    if (olMatch) {
      out.push(
        <div key={`${keyPrefix}-ol-${i}`} className="flex gap-2 pl-1">
          <span className="num shrink-0 text-muted">{olMatch[1]}</span>
          <div className="min-w-0 flex-1">{renderInline(olMatch[2])}</div>
        </div>
      );
      i += 1;
      continue;
    }

    out.push(
      <p key={`${keyPrefix}-p-${i}`} className="break-words">
        {renderInline(line)}
      </p>
    );
    i += 1;
  }

  return out;
}

export function MarkdownRenderer({
  content,
  className,
}: {
  content: string;
  className?: string;
}) {
  const blocks = content.split(/```([\s\S]*?)```/g);
  return (
    <div className={cn("space-y-1.5 text-[13px] leading-relaxed text-ink/95", className)}>
      {blocks.map((blk, bIdx) => {
        if (bIdx % 2 === 1) {
          const langMatch = blk.match(/^([a-zA-Z0-9_-]+)\r?\n([\s\S]*)$/);
          const lang = langMatch ? langMatch[1] : "";
          const code = langMatch ? langMatch[2] : blk.replace(/^\r?\n/, "");
          return <CodeBlock key={bIdx} lang={lang} code={code.replace(/\n$/, "")} />;
        }
        return <div key={bIdx} className="space-y-1">{renderTextSegment(blk, `b${bIdx}`)}</div>;
      })}
    </div>
  );
}
