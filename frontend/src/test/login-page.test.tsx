import { beforeEach, describe, it, expect, vi } from "vitest"
import { fireEvent, render, screen, waitFor } from "@/test/test-utils"
import LoginPage from "@/app/login/page"
import { server } from "@/test/mocks/server"
import { http, HttpResponse, delay } from "msw"

const params = vi.hoisted(() => ({ value: new URLSearchParams() }))

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), back: vi.fn() }),
  useSearchParams: () => params.value,
  usePathname: () => "/login",
}))

beforeEach(() => {
  params.value = new URLSearchParams()
  sessionStorage.clear()
})

const API = process.env.NEXT_PUBLIC_API_URL || "/api/v1"

// The social buttons used to be hardcoded: a provider whose secret was unset
// still rendered, and the flow only failed after a full consent round trip at
// token exchange. Now the page renders a button for exactly the providers the
// backend advertises as fully configured (id AND secret).
describe("LoginPage OAuth buttons", () => {
  it("renders both provider buttons when both are configured", async () => {
    server.use(
      http.get(`${API}/auth/providers`, () =>
        HttpResponse.json({ providers: ["google", "github"] })
      )
    )
    render(<LoginPage />)
    expect(await screen.findByRole("button", { name: "Google" })).toBeDefined()
    expect(screen.getByRole("button", { name: "GitHub" })).toBeDefined()
  })

  it("renders only the providers the backend reports as configured", async () => {
    server.use(
      http.get(`${API}/auth/providers`, () =>
        HttpResponse.json({ providers: ["google"] })
      )
    )
    render(<LoginPage />)
    expect(await screen.findByRole("button", { name: "Google" })).toBeDefined()
    expect(screen.queryByRole("button", { name: "GitHub" })).toBeNull()
  })

  it("hides the social section when no provider is configured", async () => {
    server.use(
      http.get(`${API}/auth/providers`, () =>
        HttpResponse.json({ providers: [] })
      )
    )
    render(<LoginPage />)
    expect(await screen.findByRole("button", { name: "Sign In" })).toBeDefined()
    await waitFor(() => expect(screen.queryByText("Or continue with")).toBeNull())
  })

  // Pins the invariant: while the providers lookup is in flight, no button may
  // claim a working flow — a hidden button is never a lie.
  it("shows no provider button while the check is in flight", async () => {
    server.use(
      http.get(`${API}/auth/providers`, async () => {
        await delay(50)
        return HttpResponse.json({ providers: ["google", "github"] })
      })
    )
    render(<LoginPage />)
    expect(screen.queryByRole("button", { name: "Google" })).toBeNull()
    expect(await screen.findByRole("button", { name: "Google" })).toBeDefined()
  })

  // The page is vertically centred, so the section appearing late (a free-tier
  // cold start makes the lookup slow) would jump the whole card. A skeleton
  // holds the space instead — and, per the test above, without promising a
  // provider that may not exist.
  it("holds the social section's space with a skeleton while the check is in flight", async () => {
    server.use(
      http.get(`${API}/auth/providers`, async () => {
        await delay(50)
        return HttpResponse.json({ providers: ["google", "github"] })
      })
    )
    render(<LoginPage />)
    expect(screen.getByRole("status")).toBeDefined()
    expect(screen.queryByText("Or continue with")).toBeNull()
    expect(await screen.findByRole("button", { name: "Google" })).toBeDefined()
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull())
  })
})

describe("LoginPage password visibility", () => {
  it("masks the password by default and toggles it on demand", async () => {
    server.use(
      http.get(`${API}/auth/providers`, () =>
        HttpResponse.json({ providers: [] })
      )
    )
    render(<LoginPage />)
    const password = screen.getByPlaceholderText("Password") as HTMLInputElement

    expect(password.type).toBe("password")
    fireEvent.click(screen.getByRole("button", { name: "Show password" }))
    expect(password.type).toBe("text")

    fireEvent.click(screen.getByRole("button", { name: "Hide password" }))
    expect(password.type).toBe("password")
  })

  it("keeps the typed value when the visibility is toggled", async () => {
    server.use(
      http.get(`${API}/auth/providers`, () =>
        HttpResponse.json({ providers: [] })
      )
    )
    render(<LoginPage />)
    const password = screen.getByPlaceholderText("Password") as HTMLInputElement

    fireEvent.change(password, { target: { value: "s3cret" } })
    fireEvent.click(screen.getByRole("button", { name: "Show password" }))
    expect(password.value).toBe("s3cret")
    expect(screen.getByRole("button", { name: "Hide password" })).toHaveAttribute("aria-pressed", "true")
  })
})

describe("LoginPage invite handoff", () => {
  it("carries invite_token into the registration link", () => {
    params.value = new URLSearchParams("invite_token=invite-123")
    render(<LoginPage />)
    expect(screen.getByRole("link", { name: "No account?" })).toHaveAttribute(
      "href", "/register?invite_token=invite-123"
    )
  })

  it("remembers the deep link when the proxy bounced an invite here", async () => {
    params.value = new URLSearchParams("redirect=/workspaces?invite_token=abc")
    render(<LoginPage />)
    await waitFor(() => {
      expect(sessionStorage.getItem("invite_token")).toBe("abc")
      expect(sessionStorage.getItem("redirect_after_login")).toBe("/workspaces?invite_token=abc")
    })
  })
})