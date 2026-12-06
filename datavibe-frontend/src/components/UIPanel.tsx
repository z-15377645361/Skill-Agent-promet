/**
 * UIPanel — the per-gate action strip rendered above the chat input.
 *
 * Modes (driven by ``user_action_required`` from session_state):
 *   - retry:   blocking_reason was set; show a red retry banner
 *   - confirm: 确认 / 修订意见 (orange + amber buttons)
 *   - revise / input: passive label only; user types in the input area
 *   - continue_nudge: stalled mid-flow; show a "回到输入框" focus aid
 *   - none:    nothing rendered
 *
 * The earlier ``choose`` mode (auto-parsed A/B/C buttons from prose) was
 * dropped 2026-05-20 — the parser's guesses too often disagreed with the
 * model's actual question, so users were better off reading the question
 * text and typing their answer. Only deterministic gate actions remain.
 */

import React from "react";
import type { UIMode } from "../services/sessionUtils.ts";

export const UIPanel: React.FC<{
  uiMode: UIMode;
  gateLabel: string | null;
  stageLabel: string | null;
  blockingReason: string | null;
  onConfirm: () => void;
  onRevise: () => void;
  onRetry: () => void;
  /** Stage 4+ stall — fires "继续" (no gate confirm prefix). */
  onContinue: () => void;
  /**
   * When true, all action buttons grey out and become un-clickable —
   * used so a fired confirm/retry can't be re-fired before the
   * next session_state arrives.
   */
  disabled?: boolean;
}> = ({
  uiMode,
  gateLabel,
  stageLabel,
  blockingReason,
  onConfirm,
  onRevise,
  onRetry,
  onContinue,
  disabled,
}) => {
  if (uiMode === "none") return null;

  if (uiMode === "retry") {
    return (
      <div className="mb-3 text-xs bg-red-50 border border-red-200 rounded-lg px-3 py-2">
        {blockingReason && <div className="text-red-700 font-medium">⚠️ {blockingReason}</div>}
        <button
          onClick={onRetry}
          className="mt-2 px-3 py-1.5 bg-red-600 hover:bg-red-500 text-white rounded-md text-xs font-bold transition-all"
        >
          重试
        </button>
      </div>
    );
  }

  if (uiMode === "confirm") {
    return (
      <div className="mb-3 text-xs bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
        {gateLabel && <div className="font-bold text-amber-800 mb-1">{gateLabel}</div>}
        {stageLabel && <div className="text-amber-600 mb-2">{stageLabel}</div>}
        <div className="flex gap-2 mt-2">
          <button
            onClick={onConfirm}
            disabled={disabled}
            className="px-4 py-2 bg-orange-600 hover:bg-orange-500 disabled:bg-neutral-300 disabled:cursor-not-allowed disabled:hover:bg-neutral-300 text-white rounded-md text-xs font-bold transition-all shadow"
          >
            {disabled ? "已发送…" : "确认，继续"}
          </button>
          <button
            onClick={onRevise}
            disabled={disabled}
            className="px-4 py-2 bg-white border border-amber-300 hover:bg-amber-50 disabled:bg-neutral-100 disabled:text-neutral-400 disabled:cursor-not-allowed disabled:hover:bg-neutral-100 text-amber-700 rounded-md text-xs font-bold transition-all"
          >
            修订意见
          </button>
        </div>
      </div>
    );
  }

  if (uiMode === "continue_nudge") {
    // byDesign — do NOT replace with auto-rendered "确认 / 修订" buttons.
    // Stalled mid-flow with no gate id: the model may be waiting on
    // free-form input we can't synthesize. Prior auto-send of literal
    // "继续" produced "你还没回答" bounce replies (2026-05-11).
    return (
      <div className="mb-3 text-xs bg-neutral-50 border border-neutral-200 rounded-lg px-3 py-2">
        <div className="text-neutral-600 mb-2">
          上一阶段已结束。如要继续，请在下方输入框回复
          <span className="font-mono font-semibold mx-1">继续</span>
          或按要求作答。
        </div>
        <button
          onClick={onContinue}
          disabled={disabled}
          className="px-4 py-2 bg-neutral-800 hover:bg-black disabled:bg-neutral-300 disabled:cursor-not-allowed disabled:hover:bg-neutral-300 text-white rounded-md text-xs font-bold transition-all shadow"
        >
          回到输入框
        </button>
      </div>
    );
  }

  return (
    <div className="mb-3 text-xs text-neutral-500 bg-neutral-50 border border-neutral-200 rounded-lg px-3 py-2">
      {uiMode === "revise" && gateLabel && (
        <span className="font-bold text-amber-700 mr-2">{gateLabel}</span>
      )}
      {uiMode === "revise" && "· 请提供修订意见"}
      {uiMode === "input" && stageLabel && (
        <span className="font-bold text-neutral-600 mr-2">{stageLabel}</span>
      )}
      {uiMode === "input" && "· 请补充相关信息"}
    </div>
  );
};
