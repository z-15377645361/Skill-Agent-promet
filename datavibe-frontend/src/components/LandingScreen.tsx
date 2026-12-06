/**
 * `LandingScreen` — the empty-state ("no active session") view shown when
 * the user has not opened a session yet.
 *
 * Visual direction: Bento composition over a paper backdrop, with an R3F
 * ambient scene drifting behind. Hero composer card is the primary focus;
 * three supporting cards (pipeline / capabilities / examples) sit
 * underneath as product chrome rather than marketing copy. Glass surfaces
 * (white/85 + backdrop-blur), hairline ink borders, soft paper shadows.
 *
 * Keeps the editorial type stack — Fraunces wordmark, Geist body,
 * JetBrains Mono chips — so the landing reads as the same product as the
 * in-session shell, just with a richer first impression.
 *
 * Owns nothing but presentation: the textarea is fully controlled by the
 * caller (`value` / `onChange`), and the launch button delegates to
 * `onLaunch`.
 */

import React, { Suspense, lazy, useEffect, useState } from "react";
import { motion, useReducedMotion, type Variants } from "framer-motion";

import { CreditBadge } from "./CreditBadge.tsx";

const LandingScene = lazy(() => import("./LandingScene.tsx"));

interface LandingScreenProps {
  input: string;
  isLoading: boolean;
  onInputChange: (value: string) => void;
  onLaunch: () => void;
  /**
   * 0-100 used-percentage of the user's credit pool. Mirrors the
   * chat-composer badge in ``App.tsx`` so the landing screen carries
   * the same affordance before any session is created.
   * ``undefined`` → suppress the badge (older backend / pre-/sso/auth/me state).
   */
  creditUsedPercentage?: number;
}

const containerVariants: Variants = {
  hidden: { opacity: 0 },
  show: {
    opacity: 1,
    transition: { staggerChildren: 0.09, delayChildren: 0.05 },
  },
};

const itemVariants: Variants = {
  hidden: { opacity: 0, y: 14 },
  show: {
    opacity: 1,
    y: 0,
    transition: { duration: 0.7, ease: [0.22, 1, 0.36, 1] },
  },
};

// Six buckets aligned to datavibe SKILL.md's seven actual stages
// (Stage 3.5 grouped under "网络"). Previous "5 STAGES" simplification
// undersold the workflow — users saw 5 dots, got pulled through 7 steps,
// and asked "why does this take so long". Honest mapping below.
const PIPELINE_STAGES = ["澄清", "规划", "网络", "社媒", "证据", "交付"] as const;

const CAPABILITY_ROWS: ReadonlyArray<readonly [string, string]> = [
  ["SOURCE", "多源检索 · 引用可追溯"],
  ["REASON", "结构化论证 · 可观测思考流"],
  ["DELIVER", "可分享报告 · Markdown 导出"],
];

// Mixed across ToB tech / consumer / finance / real-estate so the
// example deck doesn't pigeonhole datavibe as a "tech VC tool". Round 1
// 2026-05-12 feedback: all three previous prompts were ToB/tech, leaving
// other domains feeling unsupported.
const EXAMPLE_PROMPTS = [
  "中国新能源车进入德国市场，2026 Q1 准入风险与本地化要点",
  "稳定币监管：新加坡 / 香港最新差异及对发币方影响",
  "2026 一线城市新房去化周期与库存压力，支持拿地决策",
  "咖啡赛道：精品独立 vs 连锁中端的价格带与单店模型差异",
] as const;

export const LandingScreen: React.FC<LandingScreenProps> = ({
  input,
  isLoading,
  onInputChange,
  onLaunch,
  creditUsedPercentage,
}) => {
  // Respect prefers-reduced-motion: skip the R3F canvas entirely so users
  // who opt out of motion don't get a continuously-animating background.
  // useReducedMotion handles the watcher; we mirror it locally so the
  // Suspense boundary can be omitted on first paint when not needed.
  const reduced = useReducedMotion();
  const [sceneAllowed, setSceneAllowed] = useState(false);
  useEffect(() => {
    if (reduced) return;
    // Defer the scene one frame so the hero text paints first — keeps
    // the perceived load instant, even on cold cache.
    const id = window.requestAnimationFrame(() => setSceneAllowed(true));
    return () => window.cancelAnimationFrame(id);
  }, [reduced]);

  return (
    <div className="flex-1 overflow-y-auto relative bg-paper-50">
      {/* --- Layered atmospherics ------------------------------------- */}
      {/* Faded engineering grid + paper grain — pseudo-element layers */}
      <div aria-hidden className="absolute inset-0 grid-plate" />
      <div aria-hidden className="absolute inset-0 grain-bg" />

      {/* Warm ember gradient mesh, upper-right anchor */}
      <div
        aria-hidden
        className="pointer-events-none absolute -top-48 -right-40 w-[680px] h-[680px]"
        style={{
          background:
            "radial-gradient(closest-side, rgba(217, 83, 28, 0.22), rgba(217, 83, 28, 0.06) 55%, transparent 75%)",
        }}
      />
      {/* Cool ink wash, lower-left — adds spatial weight without color noise */}
      <div
        aria-hidden
        className="pointer-events-none absolute -bottom-48 -left-40 w-[600px] h-[600px]"
        style={{
          background: "radial-gradient(closest-side, rgba(87, 78, 64, 0.16), transparent 70%)",
        }}
      />

      {/* R3F ambient scene — pointer-events disabled so it never intercepts */}
      {sceneAllowed && (
        <Suspense fallback={null}>
          <div aria-hidden className="absolute inset-0 z-0 pointer-events-none opacity-90">
            <LandingScene />
          </div>
        </Suspense>
      )}

      {/* --- Bento composition --------------------------------------- */}
      {/* Top-anchored flow (not flex-centered) so the wordmark stays visible
       *  when bento content runs slightly taller than the viewport. py-10
       *  gives breathing room without pushing the hero off-screen on
       *  ~900px-tall laptops. */}
      <div className="relative z-10 px-6 py-10 sm:py-12">
        <motion.div
          className="w-full max-w-6xl mx-auto flex flex-col gap-8 sm:gap-10"
          variants={containerVariants}
          initial="hidden"
          animate="show"
        >
          {/* Hero — wordmark + service eyebrow */}
          <motion.header variants={itemVariants} className="text-center space-y-5">
            <p
              className="chip-mono chip-mono--ghost inline-flex"
              style={{ letterSpacing: "0.3em" }}
            >
              <span className="ember-dot animate-ember-pulse" aria-hidden />
              AI RESEARCH AGENT · STAGED WORKFLOW
            </p>
            <h1 className="display text-[64px] sm:text-[84px] lg:text-[96px] leading-[0.92] tracking-[-0.04em] text-ink-900">
              YS{" "}
              <span
                className="italic text-ember-600"
                style={{
                  fontVariationSettings: "'opsz' 144, 'SOFT' 50, 'WONK' 1",
                }}
              >
                Insight
              </span>
            </h1>
            <p className="text-ink-500 text-base sm:text-lg max-w-xl mx-auto font-light leading-relaxed">
              把研究问题交给智能体，按 <span className="mono text-ink-700 text-sm">Stage</span> /{" "}
              <span className="mono text-ink-700 text-sm">Gate</span>{" "}
              分阶段推进，沿途留下证据与可交付报告。
            </p>
            <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-2 max-w-2xl mx-auto rounded-xl border border-ember-200 bg-ember-50/70 px-4 py-3 shadow-paper">
              <span className="ember-dot animate-ember-pulse shrink-0" aria-hidden />
              <p className="text-ink-600 text-xs sm:text-sm font-normal leading-relaxed text-center sm:text-left">
                当前为 <span className="font-semibold text-ink-800">datavibe 公开体验版</span>
                ，仅接入部分数据用于功能体验；面向企业可按行业定制完整解决方案。
              </p>
              <a
                href="https://aquria.ai/products/datavibe.html"
                target="_blank"
                rel="noopener noreferrer"
                className="shrink-0 inline-flex items-center gap-1 rounded-lg bg-ember-600 hover:bg-ember-500 text-white text-xs sm:text-sm font-medium px-3 py-1.5 shadow-ember transition-colors"
              >
                了解完整方案
                <span aria-hidden>→</span>
              </a>
            </div>
          </motion.header>

          {/* Hero composer card */}
          <motion.div variants={itemVariants}>
            <ComposerCard
              input={input}
              isLoading={isLoading}
              onInputChange={onInputChange}
              onLaunch={onLaunch}
              creditUsedPercentage={creditUsedPercentage}
            />
          </motion.div>

          {/* Bento support row — pipeline / capabilities / examples */}
          <motion.div variants={itemVariants} className="grid grid-cols-1 lg:grid-cols-12 gap-4">
            <PipelineCard />
            <CapabilitiesCard />
            <ExamplesCard disabled={isLoading} onPick={(text) => onInputChange(text)} />
          </motion.div>
        </motion.div>
      </div>
    </div>
  );
};

// ---------------------------------------------------------------------------
// Composer card — extracted so the bento layout block stays scannable.
// ---------------------------------------------------------------------------

interface ComposerCardProps {
  input: string;
  isLoading: boolean;
  onInputChange: (value: string) => void;
  onLaunch: () => void;
  creditUsedPercentage?: number;
}

const ComposerCard: React.FC<ComposerCardProps> = ({
  input,
  isLoading,
  onInputChange,
  onLaunch,
  creditUsedPercentage,
}) => {
  return (
    <div className="relative bg-white/85 backdrop-blur-xl border border-ink-100 rounded-2xl shadow-paper">
      {/* Status strip — gives the composer product-grade chrome instead
       *  of an unframed textarea-on-paper feel. Pure visual; no logic. */}
      <div className="flex items-center justify-between px-5 py-3 border-b border-ink-100/70">
        <div className="flex items-center gap-2">
          <span className="chip-mono chip-mono--accent">
            <span className="ember-dot animate-ember-pulse" aria-hidden />
            READY
          </span>
          <span className="chip-mono chip-mono--ghost">SESSION · NEW</span>
        </div>
        <span className="mono text-[10px] uppercase tracking-[0.22em] text-ink-300 hidden sm:block">
          COMPOSER · v1
        </span>
      </div>

      <textarea
        value={input}
        onChange={(e) => onInputChange(e.target.value)}
        onKeyDown={(e) => {
          // ``isComposing`` guard: the Enter that confirms an IME candidate
          // must commit text to the box, not launch the session.
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            onLaunch();
          }
        }}
        placeholder="输入研究对象、决策目的、时间窗口或想验证的问题…"
        aria-label="研究主题输入框"
        className="w-full bg-transparent border-0 rounded-2xl p-6 pb-16 pr-40 focus:outline-none focus:ring-0 min-h-[148px] sm:min-h-[164px] text-base sm:text-lg resize-none transition-all placeholder:text-ink-300 text-ink-900 font-light"
        style={{ letterSpacing: "-0.005em", lineHeight: 1.55 }}
      />

      {/* Hotkey hint — terminal mono in the input's lower-left. */}
      <div className="absolute left-6 bottom-5 chip-mono chip-mono--ghost pointer-events-none">
        <kbd className="font-mono">↵</kbd>
        <span>启动</span>
        <span className="text-ink-300 mx-0.5">·</span>
        <kbd className="font-mono">⇧ ↵</kbd>
        <span>换行</span>
      </div>

      {/* Credit-quota badge — bottom-center of the composer. */}
      <div className="absolute left-1/2 -translate-x-1/2 bottom-5">
        <CreditBadge percentage={creditUsedPercentage} />
      </div>

      <button
        onClick={onLaunch}
        disabled={isLoading || !input.trim()}
        className={`absolute bottom-5 right-5 group inline-flex items-center gap-2 text-white font-medium pl-5 pr-4 py-3 rounded-xl shadow-ember transition-all duration-200
          bg-ember-600 hover:bg-ember-500
          disabled:bg-ink-300 disabled:shadow-none disabled:cursor-not-allowed
          active:translate-y-px
          ${isLoading ? "filament-track" : ""}`}
      >
        <span className="text-sm tracking-tight">{isLoading ? "启动中…" : "启动研究"}</span>
        <svg
          aria-hidden
          className="w-3.5 h-3.5 opacity-90 transition-transform group-hover:translate-x-0.5"
          viewBox="0 0 20 20"
          fill="currentColor"
        >
          <path
            fillRule="evenodd"
            d="M3 10a1 1 0 0 1 1-1h10.586l-3.293-3.293a1 1 0 0 1 1.414-1.414l5 5a1 1 0 0 1 0 1.414l-5 5a1 1 0 0 1-1.414-1.414L14.586 11H4a1 1 0 0 1-1-1z"
            clipRule="evenodd"
          />
        </svg>
      </button>
    </div>
  );
};

// ---------------------------------------------------------------------------
// Bento support cards.
// ---------------------------------------------------------------------------

const cardClasses =
  "group bg-white/70 backdrop-blur-xl border border-ink-100 rounded-2xl p-5 shadow-paper transition-all duration-300 hover:-translate-y-0.5 hover:border-ink-200 hover:shadow-[0_14px_36px_-18px_rgba(14,10,7,0.22)]";

const PipelineCard: React.FC = () => {
  return (
    <div className={`lg:col-span-5 ${cardClasses}`}>
      <div className="flex items-center justify-between mb-4">
        <span className="chip-mono">PIPELINE</span>
        <span className="mono text-[10px] uppercase tracking-[0.22em] text-ink-300 tabular-nums">
          {PIPELINE_STAGES.length} STAGES
        </span>
      </div>
      <div className="flex items-center">
        {PIPELINE_STAGES.map((label, i) => (
          <React.Fragment key={label}>
            <div className="flex flex-col items-center gap-1.5 shrink-0">
              <div
                className={`w-7 h-7 rounded-md border flex items-center justify-center mono text-[10px] tabular-nums ${
                  i === 0
                    ? "bg-ember-600 text-white border-ember-600 shadow-ember"
                    : "bg-paper-50 text-ink-400 border-ink-100"
                }`}
              >
                {i + 1}
              </div>
              <span className="text-[10px] text-ink-500 tracking-tight">{label}</span>
            </div>
            {i < PIPELINE_STAGES.length - 1 && (
              <div className="flex-1 h-px bg-ink-100 mx-1.5 -mt-4" />
            )}
          </React.Fragment>
        ))}
      </div>
      <p className="mt-5 text-xs text-ink-500 leading-relaxed">
        每阶段后设 <span className="mono text-ink-700">Gate</span>{" "}
        决策点，可确认推进、要求修订或回退重做，全过程留痕可审计。
      </p>
    </div>
  );
};

const CapabilitiesCard: React.FC = () => {
  return (
    <div className={`lg:col-span-4 ${cardClasses}`}>
      <div className="flex items-center justify-between mb-4">
        <span className="chip-mono">CAPABILITIES</span>
      </div>
      <ul className="space-y-3">
        {CAPABILITY_ROWS.map(([tag, desc]) => (
          <li key={tag} className="flex items-start gap-3">
            <span className="mono text-[10px] tracking-[0.22em] text-ember-600 mt-0.5 w-16 shrink-0">
              {tag}
            </span>
            <span className="text-xs text-ink-700 leading-relaxed">{desc}</span>
          </li>
        ))}
      </ul>
    </div>
  );
};

interface ExamplesCardProps {
  disabled: boolean;
  onPick: (prompt: string) => void;
}

const ExamplesCard: React.FC<ExamplesCardProps> = ({ disabled, onPick }) => {
  return (
    <div className={`lg:col-span-3 ${cardClasses}`}>
      <div className="flex items-center justify-between mb-4">
        <span className="chip-mono">EXAMPLES</span>
        <span className="mono text-[10px] uppercase tracking-[0.22em] text-ink-300">
          TAP TO LOAD
        </span>
      </div>
      <div className="flex flex-col gap-2">
        {EXAMPLE_PROMPTS.map((prompt) => (
          <button
            key={prompt}
            type="button"
            onClick={() => onPick(prompt)}
            disabled={disabled}
            className="text-left text-xs text-ink-700 leading-snug bg-paper-50/70 hover:bg-white border border-ink-100 hover:border-ember-300 rounded-lg px-3 py-2 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {prompt}
          </button>
        ))}
      </div>
    </div>
  );
};
