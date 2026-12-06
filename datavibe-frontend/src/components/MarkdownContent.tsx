/**
 * `MarkdownContent` — single home for the project's react-markdown
 * configuration. Imported lazily so its ~80 KB of remark / mdast / micromark
 * dependencies don't ride in the cold-boot bundle.
 *
 * Two render flavours, picked by the `variant` prop:
 *
 *   - `'message'` (default) — chat bubble styling with reset margins,
 *     soft-light fenced code, table wrapper, inline code chips. Used by
 *     `MessageBubble`.
 *   - `'document'` — bigger headings with stable `id` slugs for the
 *     ResultPanel's TOC anchors. Used by `ResultPanel` for markdown
 *     resource previews.
 *
 * Both variants share the same plugin set (`remark-gfm`, `remark-breaks`)
 * so the result chunk holds exactly one copy of those parsers.
 */

import React from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkBreaks from "remark-breaks";

const MARKDOWN_PLUGINS = [remarkGfm, remarkBreaks];

const messageComponents: Components = {
  p: ({ children }) => <p className="mb-2 last:mb-0">{children}</p>,
  // ``list-inside`` keeps the marker tight against content for short
  // single-line items, but when an item has a wrapping block child
  // (``<p>`` from a paragraph-then-nested-list pattern that
  // react-markdown emits for ``1. **bold** ... \n   - nested``),
  // ``list-inside`` puts the marker on its own line because the inner
  // ``<p>`` starts a new block. Switching to ``list-outside`` (with
  // ``pl-5`` to reserve indent room) puts the marker in the gutter,
  // so the content's first line is co-anchored regardless of whether
  // it's plain text or wrapped in a ``<p>``. 2026-05-12 finding from
  // Stage 2 outline render — "1." was orphaned on a line above
  // "综合分析报告". ``[&_p]:inline`` keeps the first paragraph inline
  // so the marker abuts the bold heading naturally.
  ul: ({ children }) => (
    <ul className="list-disc list-outside pl-5 mb-2 space-y-0.5">{children}</ul>
  ),
  ol: ({ children }) => (
    <ol className="list-decimal list-outside pl-5 mb-2 space-y-0.5">{children}</ol>
  ),
  li: ({ children }) => (
    <li className="text-sm [&>p:first-child]:inline [&>p:first-child]:mb-0">{children}</li>
  ),
  code: ({ children, ...props }) => {
    // ReactMarkdown distinguishes inline code (no className) from block code
    // (className like "language-xxx"). Inline gets the chip; block code is
    // styled by the parent <pre> below.
    const isBlock = (props as { className?: string }).className?.includes("language-");
    if (isBlock) return <code {...props}>{children}</code>;
    return <code className="bg-neutral-100 px-1 py-0.5 rounded text-xs font-mono">{children}</code>;
  },
  // Soft-light fenced-code style: dark terminal would fight Chinese prose
  // inside fences (datavibe outputs use them as callouts).
  pre: ({ children }) => (
    <pre className="bg-neutral-100 text-neutral-800 border border-neutral-200 p-3 rounded-lg overflow-x-auto mb-2 text-xs whitespace-pre-wrap break-words font-mono leading-relaxed">
      {children}
    </pre>
  ),
  blockquote: ({ children }) => (
    <blockquote className="border-l-4 border-orange-300 pl-3 italic text-neutral-600 mb-2">
      {children}
    </blockquote>
  ),
  a: ({ href, children }) => (
    <a href={href} className="text-orange-600 underline" target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ),
  h1: ({ children }) => (
    <h1 className="text-lg font-bold mb-2 mt-4 first:mt-0 text-neutral-900">{children}</h1>
  ),
  h2: ({ children }) => (
    <h2 className="text-base font-bold mb-2 mt-4 first:mt-0 text-neutral-900">{children}</h2>
  ),
  h3: ({ children }) => (
    <h3 className="text-sm font-bold mb-1 mt-3 first:mt-0 text-neutral-900">{children}</h3>
  ),
  h4: ({ children }) => (
    <h4 className="text-sm font-semibold mb-1 mt-3 first:mt-0 text-neutral-700 border-l-2 border-orange-300 pl-2">
      {children}
    </h4>
  ),
  strong: ({ children }) => <strong className="font-semibold">{children}</strong>,
  table: ({ children }) => (
    <div className="overflow-x-auto mb-3 -mx-1">
      <table className="w-full text-sm border-collapse">{children}</table>
    </div>
  ),
  thead: ({ children }) => <thead className="bg-neutral-100">{children}</thead>,
  tr: ({ children }) => <tr className="border-b border-neutral-200 last:border-0">{children}</tr>,
  th: ({ children }) => (
    <th className="px-3 py-2 text-left font-semibold text-neutral-700 align-top">{children}</th>
  ),
  td: ({ children }) => (
    <td className="px-3 py-2 align-top text-neutral-800 leading-relaxed">{children}</td>
  ),
};

// Slug derivation must match `extractHeadings` in services/sessionUtils.ts
// (TOC links would otherwise miss). Keep the regex identical.
const headingIdFromText = (text: string): string =>
  text
    .toLowerCase()
    .replace(/[^\w一-龥]+/g, "-")
    .replace(/^-|-$/g, "");

// react-markdown hands heading children as a ReactNode (string, or an array
// of strings/elements for headings with inline marks). Keep only the textual
// leaves — for plain-text headings this equals the old String(children); a
// heading with inline elements never produced a usable slug anyway.
const childrenToText = (children: React.ReactNode): string =>
  React.Children.toArray(children)
    .map((child) => (typeof child === "string" || typeof child === "number" ? String(child) : ""))
    .join("");

const documentComponents: Components = {
  h1: ({ children }) => (
    <h1
      id={`result-heading-${headingIdFromText(childrenToText(children))}`}
      className="text-2xl font-bold mt-6 mb-3"
    >
      {children}
    </h1>
  ),
  h2: ({ children }) => (
    <h2
      id={`result-heading-${headingIdFromText(childrenToText(children))}`}
      className="text-xl font-bold mt-6 mb-3"
    >
      {children}
    </h2>
  ),
  h3: ({ children }) => (
    <h3
      id={`result-heading-${headingIdFromText(childrenToText(children))}`}
      className="text-lg font-semibold mt-4 mb-2"
    >
      {children}
    </h3>
  ),
};

interface MarkdownContentProps {
  content: string;
  variant?: "message" | "document";
}

const MarkdownContent: React.FC<MarkdownContentProps> = ({ content, variant = "message" }) => {
  const components = variant === "document" ? documentComponents : messageComponents;
  return (
    <ReactMarkdown remarkPlugins={MARKDOWN_PLUGINS} components={components}>
      {content}
    </ReactMarkdown>
  );
};

export default MarkdownContent;
