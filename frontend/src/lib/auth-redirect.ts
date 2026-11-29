/** Shared rules for carrying an invite/deep link through login and signup.
 *
 * The emailed invite lands on a protected page, so the proxy bounces it through
 * /login. If the invitee has to register first — or signs in with OAuth — the
 * intent has to survive two more redirects. These helpers are deliberately
 * strict about destinations: a query parameter is attacker-controlled input.
 */

/** Accept only in-app absolute paths; `//evil.test` is a protocol-relative URL. */
export function safeInAppRedirect(value: string | null | undefined): string | null {
  if (!value || !value.startsWith("/") || value.startsWith("//")) return null
  return value
}

/** Recover an invite token nested in a `/workspaces?invite_token=...` redirect. */
export function inviteTokenFromRedirect(redirect: string | null | undefined): string | null {
  if (!redirect) return null
  try {
    return new URL(redirect, "http://localhost").searchParams.get("invite_token")
  } catch {
    return null
  }
}

/** Append the invite/deep-link intent to a /login or /register href. */
export function withAuthIntent(
  path: string,
  inviteToken: string | null | undefined,
  redirect: string | null | undefined,
): string {
  const params = new URLSearchParams()
  if (inviteToken) params.set("invite_token", inviteToken)
  const safeRedirect = safeInAppRedirect(redirect)
  if (safeRedirect) params.set("redirect", safeRedirect)
  const query = params.toString()
  return query ? `${path}?${query}` : path
}
