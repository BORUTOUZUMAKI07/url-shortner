"use client"

import { Suspense, useCallback, useEffect, useRef, useState } from "react"
import { useRouter, useSearchParams } from "next/navigation"
import Link from "next/link"
import { useForm } from "react-hook-form"
import { zodResolver } from "@hookform/resolvers/zod"
import { Button } from "@/components/ui/button"
import { auth, getErrorMessage } from "@/lib/api"
import { useQueryClient } from "@tanstack/react-query"
import { loginSchema, type LoginFormData } from "@/lib/schemas"
import { inviteTokenFromRedirect, safeInAppRedirect, withAuthIntent } from "@/lib/auth-redirect"
import { motion } from "motion/react"
import { Eye, EyeOff } from "lucide-react"

function LoginForm() {
  const router = useRouter()
  const searchParams = useSearchParams()
  const queryClient = useQueryClient()

  const { register, handleSubmit, setError, formState: { errors, isSubmitting } } = useForm<LoginFormData>({
    resolver: zodResolver(loginSchema),
  })

  // Set when the server refused the login with "Email address is not
  // verified". With REQUIRE_EMAIL_VERIFICATION on, this screen is the only
  // place a locked-out user can act — the resend below is unauthenticated for
  // exactly that reason.
  const [needsVerification, setNeedsVerification] = useState(false)
  const [pendingEmail, setPendingEmail] = useState("")
  const [resending, setResending] = useState(false)
  const [resendMsg, setResendMsg] = useState<string | null>(null)
  const [twoFactorChallenge, setTwoFactorChallenge] = useState<string | null>(null)
  const [twoFactorCode, setTwoFactorCode] = useState("")
  const [twoFactorError, setTwoFactorError] = useState("")
  const [twoFactorSubmitting, setTwoFactorSubmitting] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  // OAuth providers the backend reports as fully configured (id AND secret).
  // null = check still in flight; [] = none configured. The server is the only
  // source of truth — see auth.is_configured() requiring the secret too.
  const [oauthProviders, setOauthProviders] = useState<string[] | null>(null)
  const sessionExpired = searchParams.get("expired") === "1"

  const redirectAfterLogin = useCallback(() => {
    const inviteToken = sessionStorage.getItem("invite_token")
    if (inviteToken) {
      sessionStorage.removeItem("invite_token")
      sessionStorage.removeItem("redirect_after_login")
      router.push(`/workspaces?invite_token=${encodeURIComponent(inviteToken)}`)
      return
    }
    // The OAuth round trip replaces the URL with ?code=..., so the deep link
    // from the original /login?redirect=... lives here until sign-in finishes.
    const storedRedirect = sessionStorage.getItem("redirect_after_login")
    sessionStorage.removeItem("redirect_after_login")
    if (storedRedirect && safeInAppRedirect(storedRedirect)) {
      router.push(storedRedirect)
      return
    }
    // Honor the ?redirect= deep link the proxy set when bouncing a protected
    // page. Accept only in-app paths (starts with a single "/") to avoid an
    // open redirect.
    const redirect = safeInAppRedirect(searchParams.get("redirect"))
    if (redirect) {
      router.push(redirect)
      return
    }
    router.push("/dashboard")
  }, [router, searchParams])

  // Remember where the user was headed before leaving for /register or the
  // OAuth provider. Both round trips come back to this page with different
  // query parameters; sessionStorage is the only thing that survives them.
  const persistLoginDestination = useCallback(() => {
    const redirect = safeInAppRedirect(searchParams.get("redirect"))
    const inviteToken = searchParams.get("invite_token") || inviteTokenFromRedirect(redirect)
    if (inviteToken) sessionStorage.setItem("invite_token", inviteToken)
    if (redirect) sessionStorage.setItem("redirect_after_login", redirect)
  }, [searchParams])

  const processedRef = useRef(false)

  // Prewarm the backend (free-tier cold start: Render boots, Neon DB wakes,
  // Redis pings) while the user is still on this screen. Fire-and-forget —
  // never surfaces errors; /health keeps the real status reporting.
  useEffect(() => {
    void fetch("/api/v1/ping").catch(() => {})
  }, [])

  // The social buttons used to be hardcoded: a provider whose secret was unset
  // still rendered, and the flow only failed after a full consent round trip at
  // token exchange. Now the backend advertises only configured providers and we
  // render buttons for exactly those. On a fetch failure treat the list as
  // empty (the backend being unreachable breaks every other path on this page
  // anyway — a hidden button is never a lie).
  useEffect(() => {
    auth.providers()
      .then(({ providers }) => setOauthProviders(providers))
      .catch(() => setOauthProviders([]))
  }, [])

  useEffect(() => {
    if (processedRef.current) return
    const handoffCode = searchParams.get("code")
    if (handoffCode) {
      processedRef.current = true
      // The backend never places the refresh token in the URL — it passes a
      // short-lived one-time handoff code. Exchanging it sets the session
      // cookies server-side and returns the user alongside the tokens, so no
      // extra /auth/me hop is needed (an extra request whose failure would
      // strand the user after the one-time code is already consumed).
      auth.exchangeOauth(handoffCode)
        .then(({ user }) => queryClient.setQueryData(["me"], user))
        .then(redirectAfterLogin)
        .catch((err: unknown) =>
          setError("root", {
            message: getErrorMessage(err, "OAuth sign-in failed. Please try again."),
          }),
        )
      return
    }
    persistLoginDestination()
  }, [searchParams, redirectAfterLogin, setError, queryClient, persistLoginDestination])

  async function onSubmit(data: LoginFormData) {
    setNeedsVerification(false)
    setResendMsg(null)
    setTwoFactorError("")
    try {
      const result = await auth.login(data.email, data.password)
      if (result.two_factor_required && result.challenge_token) {
        setTwoFactorChallenge(result.challenge_token)
        setPendingEmail(data.email)
        return
      }
      queryClient.setQueryData(["me"], await auth.me())
      redirectAfterLogin()
    } catch (err: unknown) {
      const message = getErrorMessage(err, "Login failed")
      setError("root", { message })
      setNeedsVerification(message.toLowerCase().includes("not verified"))
      setPendingEmail(data.email)
    }
  }

  async function handleTwoFactorVerify(e: React.FormEvent) {
    e.preventDefault()
    if (!twoFactorChallenge) return
    setTwoFactorSubmitting(true)
    setTwoFactorError("")
    try {
      await auth.verifyTwoFactor(twoFactorChallenge, twoFactorCode.trim())
      queryClient.setQueryData(["me"], await auth.me())
      redirectAfterLogin()
    } catch (err: unknown) {
      setTwoFactorError(getErrorMessage(err, "Invalid two-factor code"))
    } finally {
      setTwoFactorSubmitting(false)
    }
  }

  async function handleResendVerification() {
    setResending(true)
    setResendMsg(null)
    try {
      const { detail } = await auth.resendVerificationForEmail(pendingEmail)
      setResendMsg(detail)
    } catch (err: unknown) {
      setResendMsg(getErrorMessage(err, "Could not resend the verification email"))
    } finally {
      setResending(false)
    }
  }

  async function handleOAuth(provider: string) {
    try {
      // Save the invite/deep link before leaving the origin. The callback comes
      // back as /login?code=... with none of the original query parameters.
      persistLoginDestination()
      const { authorization_url } = await auth.oauth(provider)
      window.location.href = authorization_url
    } catch (err: unknown) {
      setError("root", { message: getErrorMessage(err) })
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-stone-50 px-4">

      <motion.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.5 }} className="relative z-10 w-full max-w-sm">
        <div className="mb-6 text-center">
          <Link href="/" className="inline-block text-2xl font-heading font-semibold text-stone-900 hover:opacity-80 transition-opacity">LinkForge</Link>
          <p className="mt-1 text-sm text-stone-500">Sign in to your account</p>
        </div>

        {twoFactorChallenge ? (
          <form onSubmit={handleTwoFactorVerify} className="glass mb-4 space-y-4 rounded-xl p-8 shadow-lg">
            <h1 className="text-center text-2xl font-heading font-semibold tracking-tight text-stone-900">Two-Factor Authentication</h1>
            <p className="text-center text-sm text-stone-500">Enter the 6-digit code from your authenticator app, or a recovery code.</p>
            {twoFactorError && (
              <div className="rounded-lg bg-red-500/10 border border-red-500/20 px-4 py-3">
                <p className="text-center text-sm text-red-600">{twoFactorError}</p>
              </div>
            )}
            <input
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="Authentication code"
              value={twoFactorCode}
              onChange={(e) => setTwoFactorCode(e.target.value)}
              className="w-full rounded-lg border border-stone-300 bg-stone-200/50 px-3 py-2.5 text-sm text-stone-900 placeholder-stone-500 transition-colors focus:border-emerald-500 focus:outline-none focus:ring-1 focus:ring-emerald-500"
            />
            <Button type="submit" className="w-full bg-emerald-600 text-white hover:bg-emerald-700" disabled={twoFactorSubmitting || !twoFactorCode.trim()}>
              {twoFactorSubmitting ? "Verifying..." : "Verify"}
            </Button>
            <button type="button" className="w-full text-sm text-stone-500 hover:text-stone-900" onClick={() => { setTwoFactorChallenge(null); setTwoFactorCode(""); setTwoFactorError(""); }}>
              Back to sign in
            </button>
          </form>
        ) : (
        <form onSubmit={handleSubmit(onSubmit)} className="glass mb-4 space-y-4 rounded-xl p-8 shadow-lg">
          <h1 className="text-center text-2xl font-heading font-semibold tracking-tight text-stone-900">Sign In</h1>

          {sessionExpired && !errors.root && (
            <div className="rounded-lg border border-amber-500/20 bg-amber-500/10 px-4 py-3">
              <p className="text-center text-sm text-amber-800">Your session expired. Please sign in again.</p>
            </div>
          )}

          {errors.root && (
            <div className="rounded-lg bg-red-500/10 border border-red-500/20 px-4 py-3">
              <p className="text-center text-sm text-red-600">{errors.root.message}</p>
            </div>
          )}

          {needsVerification && (
            <div className="rounded-lg border border-amber-500/20 bg-amber-500/10 px-4 py-3">
              <p className="text-center text-sm text-amber-700">
                Your email isn&apos;t verified yet. Check your inbox for the original
                link, or have a new one sent below.
              </p>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="mt-2 w-full"
                onClick={handleResendVerification}
                disabled={resending}
              >
                {resending ? "Sending..." : "Resend verification email"}
              </Button>
              {resendMsg && (
                <p className="mt-2 text-center text-xs text-stone-600">{resendMsg}</p>
              )}
            </div>
          )}

          <div>
            <input type="email" placeholder="Email" {...register("email")}
              className="w-full rounded-lg border border-stone-300 bg-stone-200/50 px-3 py-2.5 text-sm text-stone-900 placeholder-stone-500 transition-colors focus:border-emerald-500 focus:outline-none focus:ring-1 focus:ring-emerald-500" />
            {errors.email && <p className="mt-1 text-xs text-red-600">{errors.email.message}</p>}
          </div>

          <div className="relative">
            <input type={showPassword ? "text" : "password"} placeholder="Password" autoComplete="current-password" {...register("password")}
              className="w-full rounded-lg border border-stone-300 bg-stone-200/50 px-3 py-2.5 pr-10 text-sm text-stone-900 placeholder-stone-500 transition-colors focus:border-emerald-500 focus:outline-none focus:ring-1 focus:ring-emerald-500" />
            <button
              type="button"
              onClick={() => setShowPassword((visible) => !visible)}
              aria-label={showPassword ? "Hide password" : "Show password"}
              aria-pressed={showPassword}
              title={showPassword ? "Hide password" : "Show password"}
              className="absolute inset-y-0 right-0 flex items-center pr-3 text-stone-500 transition-colors hover:text-stone-900 focus:outline-none focus-visible:text-emerald-600"
            >
              {showPassword ? <EyeOff className="size-4" aria-hidden="true" /> : <Eye className="size-4" aria-hidden="true" />}
            </button>
            {errors.password && <p className="mt-1 text-xs text-red-600">{errors.password.message}</p>}
          </div>

          <Button type="submit" className="w-full bg-emerald-600 text-white hover:bg-emerald-700" disabled={isSubmitting}>
            {isSubmitting ? "Signing in..." : "Sign In"}
          </Button>

          <div className="flex items-center justify-between text-sm">
            <Link href="/forgot-password" className="text-emerald-600 hover:underline">Forgot password?</Link>
            <Link href={withAuthIntent("/register", searchParams.get("invite_token"), searchParams.get("redirect"))} className="text-stone-500 hover:text-stone-900 transition-colors">No account?</Link>
          </div>
        </form>
        )}

        {/* Reserve the social section's space while the configured-provider
            lookup is in flight. The page is vertically centred, so without a
            placeholder the whole card jumps the moment the buttons arrive — and
            on a free-tier cold start that is seconds after first paint, while
            the user is already typing. The real section (and its "Or continue
            with" header) still waits for the answer, so a hidden button is
            never a lie. */}
        {!twoFactorChallenge && oauthProviders === null && (
          <div className="glass rounded-xl p-8 shadow-lg">
            <div role="status">
              <span className="sr-only">Loading sign-in options</span>
              <div aria-hidden="true" className="mx-auto mb-6 h-4 w-32 animate-pulse rounded bg-stone-200/50" />
              <div className="grid gap-3">
                <div aria-hidden="true" className="h-[42px] animate-pulse rounded-lg bg-stone-200/50" />
                <div aria-hidden="true" className="h-[42px] animate-pulse rounded-lg bg-stone-200/50" />
              </div>
            </div>
          </div>
        )}

        {!twoFactorChallenge && oauthProviders && oauthProviders.length > 0 && (
          <div className="glass rounded-xl p-8 shadow-lg">
            <div className="relative mb-6">
              <div className="absolute inset-0 flex items-center"><div className="w-full border-t border-stone-200" /></div>
              <div className="relative flex justify-center text-xs"><span className="bg-white px-2 text-stone-500">Or continue with</span></div>
            </div>
            <div className="grid gap-3">
              {oauthProviders.includes("google") && (
                <button onClick={() => handleOAuth("google")} className="group flex items-center justify-center gap-2 rounded-lg border border-stone-300 bg-white px-4 py-2.5 text-sm font-medium text-stone-900 transition-all hover:bg-stone-100 hover:shadow-lg">
                  <svg className="size-5" viewBox="0 0 24 24"><path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92a5.06 5.06 0 0 1-2.2 3.32v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.1z"/><path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"/><path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"/><path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"/></svg>
                  Google
                </button>
              )}
              {oauthProviders.includes("github") && (
                <button onClick={() => handleOAuth("github")} className="group flex items-center justify-center gap-2 rounded-lg border border-stone-300 bg-stone-200 px-4 py-2.5 text-sm font-medium text-stone-900 transition-all hover:bg-stone-300 hover:shadow-lg">
                  <svg className="size-5" fill="currentColor" viewBox="0 0 24 24"><path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0 0 24 12c0-6.63-5.37-12-12-12z"/></svg>
                  GitHub
                </button>
              )}
            </div>
          </div>
        )}

        <p className="mt-6 text-center text-xs text-stone-500">
          By continuing, you agree to our{" "}
          <Link href="/terms-of-service" className="underline underline-offset-2 hover:text-stone-700 transition-colors">Terms of Service</Link>{" "}
          and{" "}
          <Link href="/privacy-policy" className="underline underline-offset-2 hover:text-stone-700 transition-colors">Privacy Policy</Link>
        </p>
      </motion.div>
    </div>
  )
}

export default function LoginPage() {
  return <Suspense fallback={<div className="flex min-h-screen items-center justify-center bg-stone-50"><div className="size-8 animate-spin rounded-full border-2 border-emerald-500 border-t-transparent" /></div>}><LoginForm /></Suspense>
}
