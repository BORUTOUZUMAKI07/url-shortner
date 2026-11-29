import { describe, it, expect, vi } from "vitest"
import { render, screen } from "@/test/test-utils"
import RegisterPage from "@/app/register/page"

const params = vi.hoisted(() => ({ value: new URLSearchParams() }))

vi.mock("next/navigation", () => ({
  useSearchParams: () => params.value,
}))

describe("RegisterPage auth intent", () => {
  it("keeps the plain sign-in link when invited directly", () => {
    params.value = new URLSearchParams()
    render(<RegisterPage />)
    expect(screen.getAllByRole("link", { name: "Sign In" })[0]).toHaveAttribute("href", "/login")
  })

  it("carries invite_token and redirect into the sign-in link", () => {
    params.value = new URLSearchParams(
      "invite_token=invite-123&redirect=/workspaces"
    )
    render(<RegisterPage />)
    const href = screen.getAllByRole("link", { name: "Sign In" })[0].getAttribute("href") ?? ""
    expect(href).toContain("invite_token=invite-123")
    expect(href).toContain("redirect=")
    expect(href).not.toContain("//evil")
  })
})
