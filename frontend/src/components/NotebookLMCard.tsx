import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { AlertCircle, BookOpen, Link2, Loader2, RefreshCw, Trash2 } from 'lucide-react';
import {
  createNotebookLink,
  deleteNotebookLink,
  getNotebookLMStatus,
  listNotebookLinks,
  listNotebooks,
  syncNotebookLink,
  type NotebookLMLinkEntry,
} from '@/api/notebooklm';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';

function LinkRow({
  link,
  collectionId,
}: {
  link: NotebookLMLinkEntry;
  collectionId: number;
}) {
  const queryClient = useQueryClient();
  const invalidate = () => {
    queryClient.invalidateQueries({ queryKey: ['notebooklm-links', collectionId] });
    queryClient.invalidateQueries({ queryKey: ['materia-files', collectionId] });
  };
  const syncMutation = useMutation({
    mutationFn: () => syncNotebookLink(link.id),
    onSettled: invalidate,
  });
  const unlinkMutation = useMutation({
    mutationFn: () => deleteNotebookLink(collectionId, link.id),
    onSettled: invalidate,
  });
  return (
    <Card className="py-0">
      <CardContent className="px-4 py-3 flex items-center gap-3">
        <BookOpen className="size-4 text-muted-foreground shrink-0" />
        <div className="flex-1 min-w-0">
          <p className="text-sm font-medium truncate">{link.notebook_title}</p>
          <p className="text-xs text-muted-foreground">
            {link.status === 'syncing'
              ? 'Sincronizando…'
              : link.last_synced_at
                ? `Última sincronización: ${new Date(link.last_synced_at).toLocaleString()}`
                : 'Sin sincronizar'}
            {link.error_message ? ` — ${link.error_message}` : ''}
          </p>
        </div>
        {link.status === 'error' && (
          <AlertCircle className="size-4 text-destructive shrink-0" />
        )}
        <Button
          variant="outline"
          size="sm"
          onClick={() => syncMutation.mutate()}
          disabled={syncMutation.isPending || link.status === 'syncing'}
        >
          {link.status === 'syncing' ? (
            <Loader2 className="size-3.5 mr-1.5 animate-spin" />
          ) : (
            <RefreshCw className="size-3.5 mr-1.5" />
          )}
          Sincronizar
        </Button>
        <Button
          variant="ghost"
          size="icon"
          className="size-7 text-muted-foreground hover:text-destructive"
          onClick={() => unlinkMutation.mutate()}
          disabled={unlinkMutation.isPending}
        >
          <Trash2 className="size-3.5" />
        </Button>
      </CardContent>
    </Card>
  );
}

export function NotebookLMCard({ collectionId }: { collectionId: number }) {
  const queryClient = useQueryClient();
  const [picking, setPicking] = useState(false);

  const { data: status } = useQuery({
    queryKey: ['notebooklm-status'],
    queryFn: getNotebookLMStatus,
    staleTime: 60_000,
  });

  const { data: links = [] } = useQuery({
    queryKey: ['notebooklm-links', collectionId],
    queryFn: () => listNotebookLinks(collectionId),
    refetchInterval: (q) => {
      const items = (q.state.data ?? []) as NotebookLMLinkEntry[];
      return items.some((l) => l.status === 'syncing') ? 2000 : false;
    },
  });

  // When a sync finishes (links transition out of 'syncing'), refresh the
  // materia files list — the per-row invalidation fires right after the 202,
  // before any files are materialized.
  const anySyncing = links.some((l) => l.status === 'syncing');
  const prevSyncing = useRef(false);
  useEffect(() => {
    if (prevSyncing.current && !anySyncing) {
      queryClient.invalidateQueries({ queryKey: ['materia-files', collectionId] });
    }
    prevSyncing.current = anySyncing;
  }, [anySyncing, collectionId, queryClient]);

  const { data: notebooks = [], isLoading: loadingNotebooks } = useQuery({
    queryKey: ['notebooklm-notebooks'],
    queryFn: listNotebooks,
    enabled: picking && Boolean(status?.session_saved),
  });

  const linkMutation = useMutation({
    mutationFn: (notebookId: string) => createNotebookLink(collectionId, notebookId),
    onSettled: () => {
      setPicking(false);
      queryClient.invalidateQueries({ queryKey: ['notebooklm-links', collectionId] });
    },
  });

  const linkedIds = new Set(links.map((l) => l.notebook_id));
  const candidates = notebooks.filter((n) => !linkedIds.has(n.id));

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-base font-semibold">NotebookLM</h2>
        <Button
          variant="outline"
          size="sm"
          onClick={() => setPicking((v) => !v)}
          disabled={!status?.session_saved}
        >
          <Link2 className="size-3.5 mr-1.5" />
          Vincular notebook
        </Button>
      </div>

      {status && !status.session_saved && (
        <p className="text-xs text-muted-foreground">
          Sin sesión de NotebookLM. En una terminal:{' '}
          <code className="font-mono">uv run --group nblm-auth tui-transcript-nblm login</code>
        </p>
      )}
      {status?.session_saved && status.error && (
        <p className="text-xs text-destructive">
          NotebookLM no responde: {status.error}
        </p>
      )}

      {picking && (
        <Card className="py-0">
          <CardContent className="px-4 py-3 space-y-2">
            {loadingNotebooks ? (
              <Loader2 className="size-4 animate-spin text-muted-foreground" />
            ) : candidates.length === 0 ? (
              <p className="text-xs text-muted-foreground italic">
                No hay notebooks disponibles para vincular.
              </p>
            ) : (
              candidates.map((n) => (
                <button
                  key={n.id}
                  className="block w-full text-left text-sm hover:underline"
                  onClick={() => linkMutation.mutate(n.id)}
                  disabled={linkMutation.isPending}
                >
                  {n.title}
                </button>
              ))
            )}
          </CardContent>
        </Card>
      )}

      {links.map((l) => (
        <LinkRow key={l.id} link={l} collectionId={collectionId} />
      ))}
    </div>
  );
}
