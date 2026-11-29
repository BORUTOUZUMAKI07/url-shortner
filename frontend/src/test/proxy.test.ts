import { describe, it, expect } from "vitest"
import { NextRequest } from "next/server"
import { proxy } from "@/proxy"

/** A cookie that decodeTokenExp considers valid. */
function validCookie(): string {
  const payload = btoa(JSON.stringify({ exp: Math.floor(Date.now() / 1000) + 3600 }))
    .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")
  return `header.${payload}.signature`
}

function signedInRequest(url: string) {
  const request = new NextRequest(url)
  request.cookies.set("access_token", validCookie())
  return request
}

describe("proxy keeps one-time links reachable while signed in", () => {
  it("still sends a plain /login to the dashboard", () => {
    const response = proxy(signedInRequest("http://localhost/login"))
    expect(response.headers.get("location")).toBe("http://localhost/dashboard")
  })

  it.each([
    "/reset-password?token=reset-123",
    "/login?invite_token=invite-123",
    "/login?redirect=%2Fworkspaces%3Finvite_token%3Dabc",
    "/forgot-password?expired=1",
  ])("does not swallow %s", (url) => {
    const response = proxy(signedInRequest(`http://localhost${url}`))
    expect(response.headers.get("location")).toBeNull()
  })
})
