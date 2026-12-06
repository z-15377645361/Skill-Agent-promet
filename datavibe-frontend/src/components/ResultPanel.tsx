/**
 * ResultPanel — right-rail "final results" view rendered when an active
 * session has produced downloadable resources or a final result.
 *
 * Composition (top to bottom):
 *   - Header: collapse-other-panels button + filename pill + export/archive
 *   - Left nav (≥lg only): resource picker + markdown TOC
 *   - Body: HTML preview placeholder, markdown preview, plain-text preview,
 *           or "open externally" anchor for non-previewable types
 *
 * Extracted from App.tsx in E1 to keep the main component under 1100
 * lines. Dumb component — every action callback comes from the parent.
 */

import React, { Suspense, lazy, useState } from "react";
import { datavibeApi } from "../services/datavibeApi.ts";
import { logger } from "../services/logger.ts";
import {
  PREVIEWABLE_TEXT_MEDIA_TYPES,
  extractHeadings,
  isPreviewableResource,
} from "../services/sessionUtils.ts";
import type { ChatSession } from "../types.ts";
import type { ResourceInfo } from "../services/agentSkillTypes.ts";
import { ShareModal } from "./ShareModal.tsx";

// Shared markdown renderer — Vite hoists `react-markdown`/`remark` into
// the same chunk it lazy-loads for `MessageBubble`, so the parser ships
// once for both call sites.
const MarkdownContent = lazy(() => import("./MarkdownContent.tsx"));

const MODULE = "ResultPanel";

export interface ResultPanelProps {
  activeSession: ChatSession;
  /** Resources pre-ordered for display (declared `final` first). The
   *  picker renders this rather than `activeSession.resources` so the
   *  list order matches the default-selected resource in the parent. */
  resources: ResourceInfo[];
  activeResource: ResourceInfo | null;
  activePreview: string | null;
  showCollapsePanelsButton: boolean;
  onSelectResource: (resourceId: string) => void;
  onCollapseOtherPanels: () => void;
  onArchive: () => void;
}

const scrollToHeading = (id: string) => {
  const el = document.getElementById(`result-heading-${id}`);
  el?.scrollIntoView({ behavior: "smooth", block: "start" });
};

export const ResultPanel: React.FC<ResultPanelProps> = ({
  activeSession,
  resources,
  activeResource,
  activePreview,
  showCollapsePanelsButton,
  onSelectResource,
  onCollapseOtherPanels,
  onArchive,
}) => {
  const [shareUrl, setShareUrl] = useState<string | null>(null);
  const headings =
    activeResource?.media_type === "text/markdown" ? extractHeadings(activePreview || "") : [];

  const handleShare = async () => {
    if (!activeResource?.download_url) {
      logger.warn(MODULE, "share aborted: no download_url on active resource", {
        resourceId: activeResource?.resource_id,
      });
      return;
    }
    try {
      const result = await datavibeApi.createShareLink(activeResource.download_url);
      setShareUrl(result.short_url);
    } catch (err) {
      logger.error(MODULE, "failed to create share link", { err: String(err) });
    }
  };

  return (
    <div className="print-target flex-1 flex flex-col overflow-hidden bg-neutral-50/30 animate-in slide-in-from-right duration-500">
      <header className="h-16 border-b border-neutral-100 flex items-center justify-between px-8 bg-white/80 backdrop-blur-md shrink-0 z-10">
        <div className="flex items-center gap-3">
          {showCollapsePanelsButton && (
            <button
              onClick={onCollapseOtherPanels}
              className="p-1.5 hover:bg-neutral-100 rounded-md transition-colors text-neutral-400 hover:text-black focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40"
              title="展开会话与对话面板"
              aria-label="展开会话与对话面板"
            >
              <svg
                aria-hidden="true"
                className="w-4 h-4"
                fill="none"
                stroke="currentColor"
                viewBox="0 0 24 24"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth="2"
                  d="M4 6h16M4 12h16M4 18h16"
                />
              </svg>
            </button>
          )}
          <span className="text-[10px] font-bold text-neutral-400 uppercase tracking-widest">
            最终结果
          </span>
          {activeResource && (
            <>
              <div className="h-4 w-px bg-neutral-200"></div>
              <span className="text-[10px] px-2 py-0.5 rounded bg-green-50 text-green-700 border border-green-100 font-bold">
                {activeResource.filename}
              </span>
            </>
          )}
        </div>

        <div className="flex gap-3">
          <button
            onClick={() => {
              // Expand to full-screen: tell parent to collapse both sidebar and chat
              onCollapseOtherPanels();
              // Also trigger the sidebar collapse state directly via keyboard shortcut
              document.dispatchEvent(new CustomEvent("datavibe:result-fullscreen"));
            }}
            className="p-2 hover:bg-neutral-100 rounded-md transition-colors text-neutral-400 hover:text-black"
            title="全屏展示结果"
            aria-label="全屏展示结果"
          >
            <svg
              aria-hidden="true"
              className="w-4 h-4"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth="2"
                d="M4 8V4m0 0h4M4 4l5 5m11-1V4m0 0h-4m4 0l-5 5M4 16v4m0 0h4m-4 0l5-5m11 5l-5-5m5 5v-4m0 4h-4"
              />
            </svg>
          </button>
          {!activeSession.isArchived && activeSession.userConfirmedDone === true && (
            // Gate archive behind the explicit "确认完成" click — until the
            // user acknowledges the workflow is done they may still ask
            // follow-up questions, and silently allowing archive would
            // strand those mid-conversation. Once ``userConfirmedDone`` is
            // true the session is conceptually closed and archive becomes
            // the natural next step.
            <button
              onClick={onArchive}
              className="px-4 py-1.5 bg-orange-600 hover:bg-orange-500 text-white rounded-md text-xs font-bold transition-all shadow-lg shadow-orange-900/20"
            >
              存档到 Library
            </button>
          )}
        </div>
      </header>

      <div className="flex-1 overflow-hidden flex">
        <nav className="w-52 shrink-0 border-r border-neutral-100 bg-white overflow-y-auto p-4 hidden lg:block">
          <div className="text-[10px] font-bold uppercase tracking-widest text-neutral-400 mb-3">
            资源
          </div>
          <div className="space-y-2 mb-6">
            {resources.map((resource) => {
              const isFinal = resource.role === "final";
              return (
                <button
                  key={resource.resource_id}
                  onClick={() => onSelectResource(resource.resource_id)}
                  className={`w-full text-left rounded-lg border px-3 py-2 transition-all ${
                    activeResource?.resource_id === resource.resource_id
                      ? "border-orange-200 bg-orange-50 text-orange-700"
                      : "border-neutral-200 bg-white text-neutral-600 hover:border-neutral-300"
                  }`}
                >
                  <div className="flex items-center gap-1.5">
                    <span
                      className={`shrink-0 rounded px-1 py-0.5 text-[9px] font-bold uppercase tracking-wide ${
                        isFinal
                          ? "bg-orange-100 text-orange-700"
                          : "bg-neutral-100 text-neutral-500"
                      }`}
                    >
                      {isFinal ? "最终" : "中间"}
                    </span>
                    <span className="text-xs font-bold truncate">{resource.filename}</span>
                  </div>
                  <div className="text-[10px] mt-1 text-neutral-400">{resource.media_type}</div>
                </button>
              );
            })}
          </div>
          {headings.length > 0 && (
            <>
              <div className="text-[10px] font-bold uppercase tracking-widest text-neutral-400 mb-3">
                目录
              </div>
              <ul className="space-y-1">
                {headings.map((h) => (
                  <li key={h.id}>
                    <button
                      onClick={() => scrollToHeading(h.id)}
                      className={`text-left w-full text-xs hover:text-orange-600 transition-colors ${
                        h.level === 1
                          ? "font-bold text-neutral-700"
                          : h.level === 2
                            ? "text-neutral-600 pl-2"
                            : "text-neutral-500 pl-4"
                      }`}
                    >
                      {h.text}
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
        </nav>

        <div className="flex-1 overflow-y-auto p-8">
          <div className="max-w-3xl mx-auto bg-white rounded-2xl border border-neutral-100 shadow-sm p-8">
            <div className="mb-6 pb-6 border-b border-neutral-100">
              <h2 className="text-2xl font-bold text-black">{activeSession.title}</h2>
            </div>

            {activeResource?.media_type === "text/html" && (
              <div className="flex flex-col items-center justify-center min-h-[480px] bg-neutral-50 rounded-xl border border-neutral-200 gap-6 p-8">
                <div className="text-center space-y-2">
                  <div className="text-4xl">📊</div>
                  <div className="text-lg font-bold text-neutral-800">
                    {activeResource.filename}
                  </div>
                  <div className="text-sm text-neutral-500">
                    HTML 报告使用 PC 样式，请在新标签页打开以获得最佳阅读体验
                  </div>
                </div>
                <div className="flex gap-3">
                  <a
                    href={
                      activeResource.download_url
                        ? datavibeApi.resourceUrl(activeResource.download_url)
                        : "#"
                    }
                    target="_blank"
                    rel="noopener noreferrer"
                    className="px-6 py-3 bg-orange-600 hover:bg-orange-500 text-white rounded-xl text-sm font-bold transition-all shadow-lg shadow-orange-900/20"
                  >
                    在新标签页打开
                  </a>
                  <a
                    href={
                      activeResource.download_url
                        ? datavibeApi.resourceUrl(activeResource.download_url)
                        : "#"
                    }
                    download={activeResource.filename}
                    className="px-6 py-3 bg-white border border-neutral-200 hover:bg-neutral-50 text-neutral-700 rounded-xl text-sm font-bold transition-all"
                  >
                    下载 HTML
                  </a>
                  <button
                    onClick={handleShare}
                    className="px-6 py-3 bg-orange-600 hover:bg-orange-500 text-white rounded-xl text-sm font-bold transition-all shadow-lg shadow-orange-900/20"
                  >
                    分享
                  </button>
                </div>
              </div>
            )}

            {activeResource?.media_type === "text/markdown" && (
              <div className="flex flex-col items-center justify-center min-h-[200px] bg-neutral-50 rounded-xl border border-neutral-200 gap-4 p-6 mb-6">
                <div className="text-center space-y-2">
                  <div className="text-4xl">📝</div>
                  <div className="text-lg font-bold text-neutral-800">
                    {activeResource.filename}
                  </div>
                  <div className="text-sm text-neutral-500">查看原始 MD 文件</div>
                </div>
                <div className="flex gap-3">
                  <a
                    href={
                      activeResource.download_url
                        ? datavibeApi.resourceUrl(activeResource.download_url)
                        : "#"
                    }
                    target="_blank"
                    rel="noopener noreferrer"
                    className="px-6 py-3 bg-orange-600 hover:bg-orange-500 text-white rounded-xl text-sm font-bold transition-all shadow-lg shadow-orange-900/20"
                  >
                    在新标签页打开
                  </a>
                  <a
                    href={
                      activeResource.download_url
                        ? datavibeApi.resourceUrl(activeResource.download_url)
                        : "#"
                    }
                    download={activeResource.filename}
                    className="px-6 py-3 bg-white border border-neutral-200 hover:bg-neutral-50 text-neutral-700 rounded-xl text-sm font-bold transition-all"
                  >
                    下载 MD
                  </a>
                  <button
                    onClick={handleShare}
                    className="px-6 py-3 bg-orange-600 hover:bg-orange-500 text-white rounded-xl text-sm font-bold transition-all shadow-lg shadow-orange-900/20"
                  >
                    分享
                  </button>
                </div>
              </div>
            )}

            {activeResource?.media_type === "text/markdown" && activePreview && (
              <div className="prose prose-sm max-w-none prose-headings:scroll-mt-4 prose-headings:mt-6 prose-headings:mb-3 prose-h1:text-2xl prose-h1:font-bold prose-h2:text-xl prose-h2:font-bold prose-h3:text-lg prose-h3:font-semibold prose-p:my-2 prose-ul:my-2 prose-ol:my-2 prose-li:my-0.5 prose-blockquote:border-l-4 prose-blockquote:border-orange-300 prose-blockquote:bg-orange-50/50 prose-blockquote:pl-4 prose-blockquote:py-1 prose-blockquote:italic prose-code:bg-neutral-100 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-code:text-sm prose-pre:bg-neutral-900 prose-pre:text-neutral-100 prose-pre:p-4 prose-pre:rounded-xl prose-a:text-orange-600 prose-a:underline prose-strong:text-black prose-table:w-full prose-table:text-sm prose-thead:bg-neutral-50 prose-th:p-2 prose-td:p-2 prose-tr:border-b prose-tr:border-neutral-100">
                <Suspense
                  fallback={<pre className="whitespace-pre-wrap text-sm">{activePreview}</pre>}
                >
                  <MarkdownContent content={activePreview} variant="document" />
                </Suspense>
              </div>
            )}

            {activeResource &&
              PREVIEWABLE_TEXT_MEDIA_TYPES.has(activeResource.media_type) &&
              activeResource.media_type !== "text/markdown" && (
                <pre className="whitespace-pre-wrap break-words text-sm leading-relaxed bg-neutral-50 rounded-xl border border-neutral-200 p-4 overflow-x-auto">
                  {activePreview ?? "加载中..."}
                </pre>
              )}

            {activeResource && !isPreviewableResource(activeResource.media_type) && (
              <div className="space-y-4">
                <div className="text-sm text-neutral-500">当前资源类型暂不支持内嵌预览。</div>
                <a
                  href={
                    activeResource.download_url
                      ? datavibeApi.resourceUrl(activeResource.download_url)
                      : "#"
                  }
                  target="_blank"
                  rel="noopener noreferrer"
                  download={activeResource.filename}
                  className="px-4 py-2 bg-orange-600 hover:bg-orange-500 text-white rounded-lg text-sm font-bold transition-all inline-block"
                >
                  打开资源
                </a>
              </div>
            )}
          </div>
        </div>
      </div>

      {shareUrl && <ShareModal shortUrl={shareUrl} onClose={() => setShareUrl(null)} />}
    </div>
  );
};
