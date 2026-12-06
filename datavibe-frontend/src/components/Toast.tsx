/**
 * Lightweight toast system — single provider mounted once at the root,
 * `useToast()` consumed anywhere underneath.
 *
 * Why hand-rolled instead of a library:
 *   - The interaction surface is tiny (info / success / warn / error +
 *     auto-dismiss). Pulling in `react-hot-toast` / `sonner` is ~25 KB
 *     gzipped for behaviour we can write in 60 lines.
 *   - We control the styling so it matches the existing chip / badge
 *     vocabulary in `MessageBubble` and `UIPanel`.
 *
 * Toasts are NON-modal: stack bottom-right, never block input. Anything
 * the user must acknowledge belongs in the in-chat error banner or a
 * dialog, not here.
 */

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

export type ToastVariant = "info" | "success" | "warn" | "error";

export interface ToastOptions {
  variant?: ToastVariant;
  /** Auto-dismiss after `durationMs`. Pass `0` to disable auto-dismiss. */
  durationMs?: number;
}

interface ToastEntry {
  id: number;
  message: string;
  variant: ToastVariant;
  durationMs: number;
}

interface ToastApi {
  show(message: string, options?: ToastOptions): void;
  dismiss(id: number): void;
}

const ToastContext = createContext<ToastApi | null>(null);

const DEFAULT_DURATION_MS = 4000;

const VARIANT_CLASSES: Record<ToastVariant, string> = {
  info: "bg-neutral-900 text-white border-neutral-800",
  success: "bg-green-600 text-white border-green-500",
  warn: "bg-amber-500 text-white border-amber-400",
  error: "bg-red-600 text-white border-red-500",
};

export const ToastProvider: React.FC<{ children: ReactNode }> = ({ children }) => {
  const [toasts, setToasts] = useState<ToastEntry[]>([]);
  const idCounter = useRef(0);

  const dismiss = useCallback((id: number) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const show = useCallback<ToastApi["show"]>((message, options) => {
    idCounter.current += 1;
    const id = idCounter.current;
    const entry: ToastEntry = {
      id,
      message,
      variant: options?.variant ?? "info",
      durationMs: options?.durationMs ?? DEFAULT_DURATION_MS,
    };
    setToasts((prev) => [...prev, entry]);
  }, []);

  const api = useMemo<ToastApi>(() => ({ show, dismiss }), [show, dismiss]);

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div
        className="print-hidden fixed bottom-4 right-4 z-50 flex flex-col gap-2 pointer-events-none"
        aria-live="polite"
        aria-atomic="false"
      >
        {toasts.map((toast) => (
          <ToastItem key={toast.id} toast={toast} onDismiss={dismiss} />
        ))}
      </div>
    </ToastContext.Provider>
  );
};

const ToastItem: React.FC<{ toast: ToastEntry; onDismiss: (id: number) => void }> = ({
  toast,
  onDismiss,
}) => {
  useEffect(() => {
    if (toast.durationMs <= 0) return;
    const timer = setTimeout(() => onDismiss(toast.id), toast.durationMs);
    return () => clearTimeout(timer);
  }, [toast.durationMs, toast.id, onDismiss]);

  return (
    <div
      role="status"
      className={`pointer-events-auto px-4 py-2.5 rounded-lg shadow-lg border text-xs font-medium max-w-sm ${VARIANT_CLASSES[toast.variant]}`}
    >
      <div className="flex items-start gap-3">
        <span className="flex-1 break-words">{toast.message}</span>
        <button
          onClick={() => onDismiss(toast.id)}
          aria-label="关闭通知"
          className="opacity-60 hover:opacity-100 shrink-0 leading-none"
        >
          ×
        </button>
      </div>
    </div>
  );
};

// hook 与其 Provider 同文件是惯用写法；该告警仅影响 HMR 快刷，非运行时问题。
// eslint-disable-next-line react-refresh/only-export-components
export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  if (ctx === null) {
    throw new Error("useToast must be used inside <ToastProvider>");
  }
  return ctx;
}
