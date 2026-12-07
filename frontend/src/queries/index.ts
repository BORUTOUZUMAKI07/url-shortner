"use client"

import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query"
import {
  auth, urls, workspacesApi, foldersApi, tagsApi,
  apiKeysApi, webhooksApi, favoritesApi, auditApi,
} from "@/lib/api"

// Shared current-user query. Update ["me"] via cache writes/invalidation, not local copies.
export function useMe() {
  return useQuery({
    queryKey: ["me"],
    queryFn: () => auth.me(),
    staleTime: 5 * 60 * 1000,
    retry: false,
  })
}

export function useUrls(workspaceId: number | null, params?: { folder_id?: number; tag?: string; search?: string; status?: string; skip?: number; limit?: number }) {
  return useQuery({
    queryKey: ["urls", workspaceId, params],
    queryFn: () => urls.list(workspaceId, params),
    // Keep previous rows visible while a filter/search change loads.
    placeholderData: (prev) => prev,
  })
}

export function useUrl(id: number) {
  return useQuery({
    queryKey: ["url", id],
    queryFn: () => urls.get(id),
    enabled: !!id,
  })
}

export function useCreateUrlMutation() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (data: Parameters<typeof urls.create>[0]) => urls.create(data),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["urls"] }),
  })
}

export function useDeleteUrlMutation() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => urls.delete(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["urls"] }),
  })
}

export function useWorkspaces() {
  return useQuery({
    queryKey: ["workspaces"],
    queryFn: () => workspacesApi.list(),
  })
}

export function useWorkspaceMembers(workspaceId: number | null) {
  return useQuery({
    queryKey: ["workspace-members", workspaceId],
    queryFn: () => workspacesApi.members(workspaceId!),
    enabled: !!workspaceId,
  })
}

export function useFolders(workspaceId: number | null) {
  return useQuery({
    queryKey: ["folders", workspaceId],
    queryFn: () => foldersApi.list(workspaceId!),
    enabled: !!workspaceId,
  })
}

export function useTags(workspaceId: number | null) {
  return useQuery({
    queryKey: ["tags", workspaceId],
    queryFn: () => tagsApi.list(workspaceId!),
    enabled: !!workspaceId,
  })
}

export function useApiKeys() {
  return useQuery({
    queryKey: ["api-keys"],
    queryFn: () => apiKeysApi.list(),
  })
}

export function useCreateApiKeyMutation() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (name: string) => apiKeysApi.create(name),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["api-keys"] }),
  })
}

export function useFavorites() {
  return useQuery({
    queryKey: ["favorites"],
    // Backend PaginationParams.limit defaults to 20 — fetch the whole list so
    // star state on /urls is correct for every favorite, not just the first 20.
    queryFn: () => favoritesApi.list(0, 100),
  })
}

export function useAddFavoriteMutation() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (url_id: number) => favoritesApi.add(url_id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["favorites"] }),
  })
}

export function useRemoveFavoriteMutation() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (url_id: number) => favoritesApi.remove(url_id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["favorites"] }),
  })
}

export function useWebhooks(workspaceId: number | null) {
  return useQuery({
    queryKey: ["webhooks", workspaceId],
    queryFn: () => webhooksApi.list(workspaceId!),
    enabled: !!workspaceId,
  })
}

export function useAuditLogs(workspaceId: number | null, skip?: number, limit?: number) {
  return useQuery({
    queryKey: ["audit-logs", workspaceId, skip, limit],
    queryFn: () => auditApi.list(workspaceId!, skip, limit),
    enabled: !!workspaceId,
  })
}
