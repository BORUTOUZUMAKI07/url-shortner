"use client"

import { Suspense, useState, useEffect } from "react"
import { useRouter, useSearchParams } from "next/navigation"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Select } from "@/components/ui/select"
import { Badge } from "@/components/ui/badge"
import { toast } from "sonner"
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog"
import { getErrorMessage, workspacesApi } from "@/lib/api"
import { useMe } from "@/queries"
import { Plus, Users, Building2, XCircle, UserPlus, LogIn, Trash2, Pencil } from "lucide-react"

export default function WorkspacesPage() {
  return (
    <Suspense fallback={
      <div className="flex min-h-[60vh] items-center justify-center">
        <div className="size-6 animate-spin rounded-full border-2 border-emerald-600 border-t-transparent" />
      </div>
    }>
      <WorkspacesPageInner />
    </Suspense>
  )
}

function WorkspacesPageInner() {
  const router = useRouter()
  const searchParams = useSearchParams()
  // Shared ["me"] cache — the single source of truth. The old private
  // ["authMe"] query (and its setUser copy) is gone; the old query also stashed
  // the URL invite_token into sessionStorage for the login page's
  // redirectAfterLogin — that moved into the accept-invite effect below.
  const { data: user, isPending: authLoading, isError: meError } = useMe()
  const queryClient = useQueryClient()

  const [newName, setNewName] = useState("")
  const [inviteEmail, setInviteEmail] = useState("")
  const [inviteRole, setInviteRole] = useState("editor")
  const [selectedWs, setSelectedWs] = useState<number | null>(null)
  const [inviteToken, setInviteToken] = useState("")
  const [renaming, setRenaming] = useState<number | null>(null)
  const [renameValue, setRenameValue] = useState("")
  const [deleting, setDeleting] = useState<number | null>(null)

  // A dead session self-redirects via the api layer's global 401 handling;
  // this covers the non-401 me() failure (server/blob, network) like the old
  // auth-gating query did.
  useEffect(() => {
    if (meError) router.push("/login?expired=1")
  }, [meError, router])

  useEffect(() => {
    const token = searchParams.get("invite_token")
    if (token) {
      // Keep the login page's redirectAfterLogin working: the token must be
      // reachable if the invite URL is ever revisited from the sign-in screen
      // (previously stashed by the auth-gating query on this page).
      sessionStorage.setItem("invite_token", token)
      workspacesApi.acceptInvite(token).then(() => {
        toast.success("Workspace invite accepted!")
        queryClient.invalidateQueries({ queryKey: ["workspaces"] })
        router.replace("/workspaces")
      }).catch((err: unknown) => {
        toast.error(getErrorMessage(err, "Failed to accept invite"))
      }).finally(() => {
        // The token is one-time. Leaving it behind means the *next* login
        // replays this URL and shows "Invite is no longer valid".
        sessionStorage.removeItem("invite_token")
      })
    }
  }, [searchParams, router, queryClient])

  // isPending (not isLoading) is the "no data yet" signal here: `enabled:
  // !authLoading` makes this query disabled while the user is still loading,
  // and a disabled query reports isLoading=false (v5: isPending && isFetching).
  // Without isPending, the list below rendered "No workspaces yet" on every
  // cold load — the same false empty state the list pages guard against.
  const { data: workspaces = [], isPending: workspacesPending, isError: workspacesError, refetch: refetchWorkspaces } = useQuery({
    queryKey: ["workspaces"],
    queryFn: workspacesApi.list,
    enabled: !authLoading
  })

  // We fetch members and invites only for the selected workspace to optimize
  const { data: selectedMembers = [], isError: membersError, refetch: refetchMembers } = useQuery({
    queryKey: ["workspace_members", selectedWs],
    queryFn: () => workspacesApi.members(selectedWs!),
    enabled: !!selectedWs
  })

  const { data: selectedInvites = [], isError: invitesError, refetch: refetchInvites } = useQuery({
    queryKey: ["workspace_invites", selectedWs],
    queryFn: () => workspacesApi.listInvites(selectedWs!),
    enabled: !!selectedWs
  })

  // Mock the old state shape for the UI
  const members = selectedWs ? { [selectedWs]: selectedMembers } : {}
  const invites = selectedWs ? { [selectedWs]: selectedInvites } : {}

  async function handleCreate() {
    if (!newName.trim()) return
    await workspacesApi.create(newName)
    queryClient.invalidateQueries({ queryKey: ["workspaces"] })
    setNewName("")
  }

  async function handleInvite() {
    if (!selectedWs || !inviteEmail.trim()) return
    try {
      // The response carries the invite token — a bearer credential — so do
      // not display it. The backend now returns 503 instead of a fake 201 when
      // no email could actually be delivered.
      await workspacesApi.invite(selectedWs, inviteEmail.trim(), inviteRole)
      toast.success(`Invitation sent to ${inviteEmail.trim()}`, { description: "They'll receive a link to accept." })
      queryClient.invalidateQueries({ queryKey: ["workspace_members", selectedWs] })
      queryClient.invalidateQueries({ queryKey: ["workspace_invites", selectedWs] })
      setInviteEmail("")
    } catch (err: unknown) {
      toast.error(getErrorMessage(err, "Failed to send invite"))
    }
  }

  async function handleRemoveMember(wsId: number, memberId: number) {
    await workspacesApi.removeMember(wsId, memberId)
    queryClient.invalidateQueries({ queryKey: ["workspace_members", wsId] })
  }

  async function handleChangeRole(wsId: number, memberId: number, role: string) {
    await workspacesApi.updateMemberRole(wsId, memberId, role)
    queryClient.invalidateQueries({ queryKey: ["workspace_members", wsId] })
  }

  async function handleRename(wsId: number) {
    if (!renameValue.trim()) return
    await workspacesApi.rename(wsId, renameValue.trim())
    queryClient.invalidateQueries({ queryKey: ["workspaces"] })
    setRenaming(null)
    setRenameValue("")
  }

  async function handleDelete(wsId: number) {
    await workspacesApi.delete(wsId)
    queryClient.invalidateQueries({ queryKey: ["workspaces"] })
    setDeleting(null)
  }

  async function handleCancelInvite(wsId: number, inviteId: number) {
    try {
      await workspacesApi.cancelInvite(wsId, inviteId)
      queryClient.invalidateQueries({ queryKey: ["workspace_invites", wsId] })
      toast.success("Invite cancelled")
    } catch (err: unknown) {
      toast.error(getErrorMessage(err, "Failed to cancel invite"))
    }
  }

  async function handleAcceptInvite() {
    if (!inviteToken.trim()) return
    try {
      await workspacesApi.acceptInvite(inviteToken.trim())
      toast.success("Invite accepted successfully!")
      setInviteToken("")
      queryClient.invalidateQueries({ queryKey: ["workspaces"] })
    } catch (err: unknown) {
      toast.error(getErrorMessage(err, "Failed to accept invite"))
    }
  }

  const myRole = (wsId: number) => members[wsId]?.find(m => m.user_id === user?.id)?.role
  const isOwner = (wsId: number) => workspaces.find(w => w.id === wsId)?.owner_id === user?.id
  const isAdmin = (wsId: number) => isOwner(wsId) || myRole(wsId) === "admin"
  const canManage = (wsId: number) => isAdmin(wsId)

  return (
    <div className="p-6">
      <div className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-start gap-3">
        <div className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-amber-500/10 text-amber-600">
          <Building2 className="size-4.5" />
        </div>
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-2xl font-heading font-semibold tracking-tight">Workspaces</h1>
            {user?.is_superadmin && <Badge className="bg-amber-600 text-white">Superadmin</Badge>}
          </div>
          <p className="text-sm text-muted-foreground">Collaborate with your team.</p>
        </div>
        </div>
        <Dialog>
          <DialogTrigger asChild>
            <Button variant="outline"><LogIn className="mr-1 size-4" />Accept Invite</Button>
          </DialogTrigger>
          <DialogContent>
            <DialogHeader><DialogTitle>Accept Workspace Invite</DialogTitle></DialogHeader>
            <p className="text-sm text-muted-foreground">Paste the invite token from the email to accept.</p>
            <div className="flex gap-2">
              <Input placeholder="Paste invite token" value={inviteToken} onValueChange={(v) => setInviteToken(v)} />
              <Button onClick={handleAcceptInvite}>Accept</Button>
            </div>
          </DialogContent>
        </Dialog>
      </div>

      <Card className="mb-6">
        <CardHeader><CardTitle>Create Workspace</CardTitle></CardHeader>
        <CardContent className="flex flex-col gap-2 sm:flex-row">
          <Input placeholder="Workspace name" value={newName} onValueChange={(v) => setNewName(v)} className="w-full" />
          <Button onClick={handleCreate} className="bg-emerald-600 text-white hover:bg-emerald-700 shrink-0">
            <Plus className="mr-1 size-4" />Create
          </Button>
        </CardContent>
      </Card>

      <div className="space-y-4">
        {workspacesError ? (
          <div className="rounded-xl border border-red-500/30 bg-red-500/5 p-12 text-center">
            <Building2 className="mx-auto mb-3 size-10 text-red-600" />
            <p className="text-lg font-medium">Failed to load workspaces</p>
            <p className="mt-1 text-sm text-muted-foreground">Something went wrong while fetching your workspaces.</p>
            <Button variant="outline" className="mt-4" onClick={() => refetchWorkspaces()}>Try again</Button>
          </div>
        ) : workspacesPending ? null : workspaces.length === 0 ? (
          <div className="rounded-xl border-2 border-dashed border-stone-300 p-16 text-center">
            <Building2 className="mx-auto mb-3 size-10 text-muted-foreground" />
            <p className="text-lg font-medium">No workspaces yet</p>
            <p className="mt-1 text-sm text-muted-foreground">Create a workspace to collaborate.</p>
          </div>
        ) : (
          workspaces.map((ws) => (
            <Card key={ws.id}>
              <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  {renaming === ws.id ? (
                    <div className="flex flex-wrap gap-2 w-full">
                      <Input value={renameValue} onValueChange={(v) => setRenameValue(v)}
                        className="h-8 w-full sm:w-48" autoFocus onKeyDown={(e) => e.key === "Enter" && handleRename(ws.id)} />
                      <Button size="sm" onClick={() => handleRename(ws.id)}>Save</Button>
                      <Button size="sm" variant="outline" onClick={() => setRenaming(null)}>Cancel</Button>
                    </div>
                  ) : (
                    <>
                      <CardTitle className="break-all">{ws.name}</CardTitle>
                      {isOwner(ws.id) && (
                        <Button variant="ghost" size="xs" onClick={() => { setRenaming(ws.id); setRenameValue(ws.name) }}>
                          <Pencil className="size-3.5" />
                        </Button>
                      )}
                    </>
                  )}
                  <p className="text-xs text-muted-foreground">Owner ID: {ws.owner_id}</p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {isOwner(ws.id) && (
                    <>
                      <Button variant="outline" size="sm"
                        onClick={() => setDeleting(ws.id)}
                      >
                        <Trash2 className="size-4 text-destructive" />
                      </Button>
                      {deleting === ws.id && (
                        <div className="flex gap-1">
                          <Button size="sm" variant="destructive" onClick={() => handleDelete(ws.id)}>Confirm</Button>
                          <Button size="sm" variant="outline" onClick={() => setDeleting(null)}>Cancel</Button>
                        </div>
                      )}
                    </>
                  )}
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setSelectedWs(selectedWs === ws.id ? null : ws.id)}
                  >
                    <Users className="mr-1 size-4" /> Members ({(members[ws.id] || []).length})
                  </Button>
                </div>
              </CardHeader>

              {selectedWs === ws.id && (
                <CardContent>
                  <p className="mb-3 text-sm font-medium">Members</p>
                  {membersError ? (
                    <p className="mb-4 rounded-lg border border-red-500/30 bg-red-500/5 px-3 py-2 text-xs text-red-600">
                      Failed to load members. <button className="underline" onClick={() => refetchMembers()}>Retry</button>
                    </p>
                  ) : (
                    <div className="mb-4 space-y-2">
                      {members[ws.id]?.map((m) => (
                        <div key={m.id} className="flex flex-col gap-2 rounded-lg bg-muted px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-sm font-medium break-all">{m.email}</span>
                            {isOwner(ws.id) ? (
                              <Select value={m.role} onChange={(e) => handleChangeRole(ws.id, m.id, e.target.value)}
                                className="h-7 w-24 text-xs">
                                <option value="viewer">Viewer</option>
                                <option value="editor">Editor</option>
                                <option value="admin">Admin</option>
                              </Select>
                            ) : (
                              <Badge variant="outline" className="capitalize text-xs">{m.role}</Badge>
                            )}
                          </div>
                          {isAdmin(ws.id) && m.user_id !== user?.id && (
                            <Button variant="ghost" size="xs" onClick={() => handleRemoveMember(ws.id, m.id)}>
                              <XCircle className="size-3.5 text-destructive" />
                            </Button>
                          )}
                        </div>
                      ))}
                    </div>
                  )}

                  {invitesError ? (
                    <p className="mb-4 rounded-lg border border-red-500/30 bg-red-500/5 px-3 py-2 text-xs text-red-600">
                      Failed to load invites. <button className="underline" onClick={() => refetchInvites()}>Retry</button>
                    </p>
                  ) : invites[ws.id]?.length > 0 && (
                    <>
                      <p className="mb-2 text-sm font-medium">Pending Invites</p>
                      <div className="mb-4 space-y-2">
                        {invites[ws.id]?.map((inv) => (
                          <div key={inv.id} className="flex flex-col gap-2 rounded-lg bg-amber-500/10 px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
                            <span className="text-sm break-all">{inv.email} <span className="text-xs text-muted-foreground capitalize">({inv.role})</span></span>
                            {isAdmin(ws.id) && (
                              <Button variant="ghost" size="xs" onClick={() => handleCancelInvite(ws.id, inv.id)}>
                                <XCircle className="size-3.5 text-destructive" />
                              </Button>
                            )}
                          </div>
                        ))}
                      </div>
                    </>
                  )}

                  {canManage(ws.id) && (
                    <div className="flex flex-col gap-2 sm:flex-row">
                      <Input placeholder="Email to invite" value={inviteEmail} onValueChange={(v) => setInviteEmail(v)} className="w-full" />
                      <Select value={inviteRole} onChange={(e) => setInviteRole(e.target.value)} className="w-full sm:w-28">
                        <option value="viewer">Viewer</option>
                        <option value="editor">Editor</option>
                        <option value="admin">Admin</option>
                      </Select>
                      <Button onClick={handleInvite}><UserPlus className="mr-1 size-4" />Invite</Button>
                    </div>
                  )}
                </CardContent>
              )}
            </Card>
          ))
        )}
      </div>
    </div>
  )
}
