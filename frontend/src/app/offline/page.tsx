export const metadata = {
  title: "Offline - LinkForge",
};

export default function OfflinePage() {
  return (
    <main className="min-h-screen bg-stone-50 px-6 py-16">
      <div className="mx-auto max-w-lg rounded-2xl border border-stone-200 bg-white p-8 text-center shadow-sm">
        <p className="text-xs font-semibold uppercase tracking-[0.2em] text-emerald-600">Offline</p>
        <h1 className="mt-3 text-3xl font-heading font-semibold text-stone-900">You&apos;re offline</h1>
        <p className="mt-3 text-sm leading-6 text-stone-600">
          LinkForge needs an internet connection for live data and account actions. Check your connection and try again.
        </p>
        <a
          href="/dashboard"
          className="mt-6 inline-flex h-11 items-center justify-center rounded-xl bg-emerald-600 px-5 text-sm font-medium text-white hover:bg-emerald-700 transition-colors"
        >
          Try again
        </a>
      </div>
    </main>
  );
}
