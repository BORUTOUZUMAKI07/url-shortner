"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { Download } from "lucide-react";
import { toast } from "sonner";

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed"; platform: string }>;
}

function isIosDevice() {
  if (typeof window === "undefined") return false;
  const ua = window.navigator.userAgent.toLowerCase();
  return /iphone|ipad|ipod/.test(ua) || (ua.includes("mac") && "ontouchend" in document);
}

function getStandalone() {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  return (
    window.matchMedia("(display-mode: standalone)").matches ||
    (window.navigator as Navigator & { standalone?: boolean }).standalone === true
  );
}

function subscribeStandalone(onStoreChange: () => void) {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return () => {};
  const media = window.matchMedia("(display-mode: standalone)");
  const handler = () => onStoreChange();
  media.addEventListener?.("change", handler);
  window.addEventListener("appinstalled", handler);
  return () => {
    media.removeEventListener?.("change", handler);
    window.removeEventListener("appinstalled", handler);
  };
}

export function InstallAppButton({ className }: { className?: string }) {
  const [deferredPrompt, setDeferredPrompt] = useState<BeforeInstallPromptEvent | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const standalone = useSyncExternalStore(subscribeStandalone, getStandalone, () => false);
  const showIosHelp = useSyncExternalStore(() => () => {}, isIosDevice, () => false);

  useEffect(() => {
    if (typeof window === "undefined") return;

    const onBeforeInstallPrompt = (event: Event) => {
      event.preventDefault();
      setDeferredPrompt(event as BeforeInstallPromptEvent);
    };

    window.addEventListener("beforeinstallprompt", onBeforeInstallPrompt);
    return () => {
      window.removeEventListener("beforeinstallprompt", onBeforeInstallPrompt);
    };
  }, []);

  if (standalone || dismissed || (!deferredPrompt && !showIosHelp)) return null;

  const install = async () => {
    if (!deferredPrompt) {
      toast.info("On iPhone/iPad: tap Share, then “Add to Home Screen”.");
      return;
    }
    try {
      await deferredPrompt.prompt();
      await deferredPrompt.userChoice;
    } finally {
      setDeferredPrompt(null);
      setDismissed(true);
    }
  };

  return (
    <button type="button" onClick={install} className={className}>
      <Download className="size-4" />
      Install app
    </button>
  );
}
