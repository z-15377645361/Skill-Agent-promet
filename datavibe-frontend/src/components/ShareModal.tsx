import React, { useEffect, useRef, useState } from "react";
import { logger } from "../services/logger";

const MODULE = "ShareModal";
const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

const getCopyStatusMessage = (copyError: string | null, copied: boolean) => {
  if (copyError) {
    return copyError;
  }

  return copied ? "分享链接已复制" : "";
};

const AlertIcon: React.FC = () => (
  <span aria-hidden="true" style={{ fontWeight: "bold", lineHeight: 1.2 }}>
    !
  </span>
);

interface ShareModalProps {
  shortUrl: string;
  onClose: () => void;
}

export const ShareModal: React.FC<ShareModalProps> = ({ shortUrl, onClose }) => {
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const previouslyFocusedElementRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    previouslyFocusedElementRef.current = document.activeElement as HTMLElement | null;
    closeButtonRef.current?.focus();

    return () => {
      previouslyFocusedElementRef.current?.focus();
    };
  }, []);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
        return;
      }

      if (event.key !== "Tab") {
        return;
      }

      const dialogEl = dialogRef.current;
      if (!dialogEl) {
        return;
      }

      const focusableElements = Array.from(
        dialogEl.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      );
      const first = focusableElements[0];
      const last = focusableElements.at(-1);
      const active = document.activeElement as HTMLElement | null;

      if (!first || !last) {
        event.preventDefault();
        dialogEl.focus();
        return;
      }

      if (event.shiftKey && (active === first || !dialogEl.contains(active))) {
        event.preventDefault();
        last.focus();
        return;
      }

      if (!event.shiftKey && (active === last || !dialogEl.contains(active))) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [onClose]);

  const handleCopy = async () => {
    setCopyError(null);
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error("Clipboard API unavailable: browser does not support clipboard writes.");
      }

      if (!window.isSecureContext) {
        throw new Error("Clipboard API unavailable: page is not running in a secure context.");
      }

      await navigator.clipboard.writeText(shortUrl);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch (err) {
      const errorName = err instanceof Error ? err.name : "";
      const errorMessage = err instanceof Error ? err.message : String(err);

      let userMessage = "无法自动复制，请手动复制链接。";
      if (errorMessage.includes("browser does not support")) {
        userMessage = "当前浏览器不支持自动复制，请手动复制链接。";
      } else if (errorMessage.includes("secure context")) {
        userMessage = "当前页面不是安全上下文，请手动复制链接。";
      } else if (errorName === "NotAllowedError") {
        userMessage = "复制权限被拒绝，请允许剪贴板权限后重试，或手动复制链接。";
      }

      logger.warn(MODULE, "clipboard copy failed", { err: errorMessage, errorName });
      setCopyError(userMessage);
    }
  };

  return (
    <div
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 9999,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        backgroundColor: "rgba(0,0,0,0.5)",
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="share-modal-title"
        tabIndex={-1}
        style={{
          position: "relative",
          zIndex: 1,
          backgroundColor: "white",
          borderRadius: "16px",
          boxShadow: "0 25px 50px -12px rgba(0, 0, 0, 0.25)",
          width: "100%",
          maxWidth: "28rem",
          margin: "1rem",
          padding: "1.5rem",
          display: "flex",
          flexDirection: "column",
          gap: "1rem",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <h3
            id="share-modal-title"
            style={{ fontSize: "1.25rem", fontWeight: "bold", color: "black" }}
          >
            分享链接
          </h3>
          <button
            type="button"
            ref={closeButtonRef}
            onClick={onClose}
            aria-label="关闭分享弹窗"
            style={{
              background: "none",
              border: "none",
              fontSize: "1.5rem",
              color: "#9ca3af",
              cursor: "pointer",
              width: "2rem",
              height: "2rem",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              borderRadius: "9999px",
            }}
          >
            <span aria-hidden="true">×</span>
          </button>
        </div>

        <p style={{ fontSize: "0.875rem", color: "#6b7280" }}>
          链接有效期 3 天，只限登录用户访问。每个链接同一时间只能被一个用户占用。
        </p>

        <div style={{ display: "flex", gap: "0.5rem" }}>
          <input
            type="text"
            readOnly
            aria-label="分享链接 URL"
            value={shortUrl}
            style={{
              flex: 1,
              padding: "0.75rem 1rem",
              backgroundColor: "#f9fafb",
              border: "1px solid #e5e7eb",
              borderRadius: "12px",
              fontSize: "0.875rem",
              color: "#374151",
            }}
          />
          <button
            type="button"
            onClick={handleCopy}
            aria-label={copied ? "分享链接已复制" : "复制分享链接"}
            style={{
              padding: "0.75rem 1.5rem",
              backgroundColor: "var(--ember-600, #b45309)",
              color: "white",
              borderRadius: "12px",
              fontSize: "0.875rem",
              fontWeight: "bold",
              border: "none",
              cursor: "pointer",
            }}
          >
            {copied ? "已复制" : "复制"}
          </button>
        </div>
        <div
          role="status"
          aria-live="polite"
          aria-atomic="true"
          style={{
            position: "absolute",
            width: "1px",
            height: "1px",
            padding: 0,
            margin: "-1px",
            overflow: "hidden",
            clip: "rect(0, 0, 0, 0)",
            whiteSpace: "nowrap",
            border: 0,
          }}
        >
          {getCopyStatusMessage(copyError, copied)}
        </div>
        {copyError ? (
          <div
            role="alert"
            style={{
              display: "flex",
              alignItems: "flex-start",
              gap: "0.375rem",
              margin: 0,
              padding: "0.625rem 0.75rem",
              borderLeft: "4px solid #b91c1c",
              backgroundColor: "#fef2f2",
              color: "#7f1d1d",
              borderRadius: "8px",
              fontSize: "0.875rem",
            }}
          >
            <AlertIcon />
            <p style={{ margin: 0 }}>
              <strong>错误：</strong>
              {copyError}
            </p>
          </div>
        ) : null}
      </div>
    </div>
  );
};
