import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Bot,
  ChevronDown,
  ChevronRight,
  Database,
  Loader2,
  Plus,
  Send,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import { toast } from "sonner";
import {
  deleteAgentThread,
  fetchAgentMessages,
  fetchAgentThreads,
  sendAgentChatMessage,
} from "@/api/endpoints";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useAgentChatStore } from "@/stores/useAgentChatStore";
import { useMarketStore } from "@/stores/useMarketStore";
import type { AgentChatMessage } from "@/types/agent";
import { cn } from "@/utils/cn";

const QUICK_PROMPTS = [
  "用通俗语言解释 S1 可调 4 个参数与锁死风控红线的含义",
  "审计当前优化会话是否存在过拟合风险，能上实盘吗？",
  "分析当前最优实验的 OOS 最差亏损单和横盘磨损",
  "检查当前实盘退化监控状态与已签发参数包",
];

function renderInline(text: string): ReactNode[] {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return parts.map((seg, i) => {
    if (seg.startsWith("**") && seg.endsWith("**") && seg.length > 4) {
      return (
        <strong key={i} className="font-semibold text-ink">
          {seg.slice(2, -2)}
        </strong>
      );
    }
    if (seg.startsWith("`") && seg.endsWith("`") && seg.length > 2) {
      return (
        <code
          key={i}
          className="rounded bg-canvas px-1 py-0.5 font-mono text-[11px] text-accent-soft"
        >
          {seg.slice(1, -1)}
        </code>
      );
    }
    return <Fragment key={i}>{seg}</Fragment>;
  });
}

function SafeMarkdown({ content }: { content: string }) {
  const blocks = content.split(/```([\s\S]*?)```/g);
  return (
    <div className="space-y-1.5 text-[12.5px] leading-relaxed text-ink/95">
      {blocks.map((blk, bIdx) => {
        if (bIdx % 2 === 1) {
          const code = blk.replace(/^[a-zA-Z0-9_-]*\n/, "");
          return (
            <pre
              key={bIdx}
              className="overflow-x-auto rounded border border-line bg-canvas p-2 font-mono text-[11px] text-ink"
            >
              {code}
            </pre>
          );
        }
        const lines = blk.split("\n");
        return (
          <div key={bIdx} className="space-y-1">
            {lines.map((line, lIdx) => {
              const trimmed = line.trim();
              if (!trimmed) return <div key={lIdx} className="h-1" />;
              if (trimmed.startsWith("### ")) {
                return (
                  <div key={lIdx} className="pt-1 text-xs font-semibold text-accent-soft">
                    {renderInline(trimmed.slice(4))}
                  </div>
                );
              }
              if (trimmed.startsWith("## ")) {
                return (
                  <div key={lIdx} className="pt-1 text-[13px] font-semibold text-ink">
                    {renderInline(trimmed.slice(3))}
                  </div>
                );
              }
              if (/^[-*]\s+/.test(trimmed)) {
                return (
                  <div key={lIdx} className="flex gap-1.5 pl-1">
                    <span className="text-muted">•</span>
                    <div className="min-w-0 flex-1">{renderInline(trimmed.replace(/^[-*]\s+/, ""))}</div>
                  </div>
                );
              }
              if (/^\d+\.\s+/.test(trimmed)) {
                const match = trimmed.match(/^(\d+\.)\s+(.*)$/);
                return (
                  <div key={lIdx} className="flex gap-1.5 pl-1">
                    <span className="num shrink-0 text-muted">{match?.[1]}</span>
                    <div className="min-w-0 flex-1">{renderInline(match?.[2] ?? "")}</div>
                  </div>
                );
              }
              return <p key={lIdx}>{renderInline(line)}</p>;
            })}
          </div>
        );
      })}
    </div>
  );
}

export function AgentChatDrawer() {
  const location = useLocation();
  const queryClient = useQueryClient();

  const open = useAgentChatStore((s) => s.open);
  const activeThreadId = useAgentChatStore((s) => s.activeThreadId);
  const contextSessionId = useAgentChatStore((s) => s.contextSessionId);
  const draftPrompt = useAgentChatStore((s) => s.draftPrompt);
  const setOpen = useAgentChatStore((s) => s.setOpen);
  const setActiveThreadId = useAgentChatStore((s) => s.setActiveThreadId);
  const clearDraftPrompt = useAgentChatStore((s) => s.clearDraftPrompt);
  const activeSymbol = useMarketStore((s) => s.activeSymbol);

  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [localMessages, setLocalMessages] = useState<AgentChatMessage[]>([]);
  const [expandedTraces, setExpandedTraces] = useState<Set<number>>(new Set());
  const scrollEndRef = useRef<HTMLDivElement | null>(null);

  const threadsQuery = useQuery({
    queryKey: ["agent-threads"],
    queryFn: fetchAgentThreads,
    enabled: open,
  });

  const messagesQuery = useQuery({
    queryKey: ["agent-messages", activeThreadId],
    queryFn: () => fetchAgentMessages(activeThreadId as string),
    enabled: open && Boolean(activeThreadId),
  });

  useEffect(() => {
    if (!activeThreadId) {
      setLocalMessages([]);
      return;
    }
    if (messagesQuery.data) {
      setLocalMessages(messagesQuery.data);
    }
  }, [activeThreadId, messagesQuery.data]);

  useEffect(() => {
    if (open && !activeThreadId && threadsQuery.data?.length) {
      setActiveThreadId(threadsQuery.data[0].threadId);
    }
  }, [open, activeThreadId, threadsQuery.data, setActiveThreadId]);

  useEffect(() => {
    if (draftPrompt && open) {
      setInput(draftPrompt);
      clearDraftPrompt();
    }
  }, [draftPrompt, open, clearDraftPrompt]);

  useEffect(() => {
    if (!open) return;
    scrollEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [open, localMessages.length, sending]);

  if (!open) return null;

  const toggleTrace = (id: number) => {
    setExpandedTraces((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleSend = async (rawText?: string) => {
    const text = (rawText ?? input).trim();
    if (!text || sending) return;
    setInput("");
    setSending(true);

    const tempUserMsg: AgentChatMessage = {
      id: -Date.now(),
      threadId: activeThreadId ?? "pending",
      role: "user",
      content: text,
      toolCalls: [],
      model: "",
      createdAtTs: Date.now(),
    };
    setLocalMessages((prev) => [...prev, tempUserMsg]);

    try {
      const reply = await sendAgentChatMessage({
        threadId: activeThreadId,
        message: text,
        context: {
          route: location.pathname,
          sessionId: contextSessionId,
          symbol: activeSymbol,
        },
      });
      if (reply.threadId !== activeThreadId) {
        setActiveThreadId(reply.threadId);
      }
      setLocalMessages((prev) => {
        const filtered = prev.filter((m) => m.id !== tempUserMsg.id);
        return [...filtered, reply.userMessage, reply.assistantMessage];
      });
      void queryClient.invalidateQueries({ queryKey: ["agent-threads"] });
      void queryClient.invalidateQueries({ queryKey: ["agent-messages", reply.threadId] });
    } catch (err) {
      setLocalMessages((prev) => prev.filter((m) => m.id !== tempUserMsg.id));
      toast.error(err instanceof Error ? err.message : "发送消息失败");
      setInput(text);
    } finally {
      setSending(false);
    }
  };

  const handleNewThread = () => {
    setActiveThreadId(null);
    setLocalMessages([]);
    setExpandedTraces(new Set());
  };

  const handleDeleteThread = async () => {
    if (!activeThreadId) return;
    try {
      await deleteAgentThread(activeThreadId);
      setActiveThreadId(null);
      setLocalMessages([]);
      await queryClient.invalidateQueries({ queryKey: ["agent-threads"] });
      toast.info("已删除该对话线程");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "删除失败");
    }
  };

  return (
    <aside
      aria-label="AI 量化审计对话面板"
      className="fixed inset-y-0 right-0 z-40 flex w-[min(94vw,460px)] flex-col border-l border-line-strong bg-panel shadow-[0_0_50px_rgba(0,0,0,0.65)]"
    >
      {/* 头部 */}
      <header className="shrink-0 space-y-2 border-b border-line bg-elevated/60 px-4 py-3">
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
            <Bot className="h-4 w-4 shrink-0 text-accent-soft" />
            <span className="truncate text-sm font-semibold text-ink">AI 量化审计助手</span>
            <Badge variant="up" className="shrink-0 text-[10px]">
              <ShieldCheck className="h-3 w-3" /> 只读安全
            </Badge>
          </div>
          <Button
            variant="ghost"
            size="icon"
            className="h-7 w-7 text-muted hover:text-ink"
            onClick={() => setOpen(false)}
            aria-label="关闭对话面板"
          >
            <X className="h-4 w-4" />
          </Button>
        </div>

        <div className="flex items-center gap-1.5">
          <div className="min-w-0 flex-1">
            <Select
              value={activeThreadId ?? "__new__"}
              onValueChange={(v) => {
                if (v === "__new__") handleNewThread();
                else setActiveThreadId(v);
              }}
            >
              <SelectTrigger className="h-7 text-xs">
                <SelectValue placeholder="新对话" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="__new__">+ 当前新对话（未保存）</SelectItem>
                {(threadsQuery.data ?? []).map((t) => (
                  <SelectItem key={t.threadId} value={t.threadId}>
                    {t.title}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <Button variant="secondary" size="xs" onClick={handleNewThread} title="开启新对话">
            <Plus className="h-3.5 w-3.5" /> 新对话
          </Button>
          {activeThreadId ? (
            <Button
              variant="ghost"
              size="icon"
              className="h-7 w-7 text-muted hover:text-down"
              onClick={handleDeleteThread}
              title="删除当前对话"
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
          ) : null}
        </div>

        <div className="num flex flex-wrap items-center gap-1.5 text-[10px] text-muted">
          <span className="rounded border border-line bg-canvas px-1.5 py-0.5">
            页面：{location.pathname}
          </span>
          {contextSessionId ? (
            <span className="rounded border border-accent/40 bg-accent/10 px-1.5 py-0.5 text-accent-soft">
              已关联会话：{contextSessionId.replace(/^opt_/, "")}
            </span>
          ) : null}
        </div>
      </header>

      {/* 消息列表 */}
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3 space-y-3">
        {!localMessages.length ? (
          <div className="space-y-3 pt-4">
            <div className="rounded-md border border-line bg-elevated/40 p-3 text-xs leading-relaxed text-muted">
              我是你的<strong className="text-ink">只读量化审计与答疑助手</strong>。你可以随时问我看不懂的参数、指标公式，或让我直接查 SQLite 账本帮你审计某次优化会话的过拟合风险。
            </div>
            <div className="space-y-1.5">
              <div className="text-[11px] font-medium text-muted">快捷提问</div>
              {QUICK_PROMPTS.map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => void handleSend(q)}
                  className="w-full rounded-md border border-line bg-canvas px-3 py-2 text-left text-xs text-ink transition-colors hover:border-accent/50 hover:bg-hover"
                >
                  {q}
                </button>
              ))}
            </div>
          </div>
        ) : null}

        {localMessages.map((msg) => {
          const isUser = msg.role === "user";
          const traceOpen = expandedTraces.has(msg.id);
          return (
            <div
              key={msg.id}
              className={cn("flex flex-col", isUser ? "items-end" : "items-start")}
            >
              <div
                className={cn(
                  "max-w-[92%] rounded-lg px-3 py-2.5",
                  isUser
                    ? "bg-accent text-white text-[12.5px] leading-relaxed"
                    : "border border-line bg-elevated/60 text-ink"
                )}
              >
                {isUser ? (
                  <div className="whitespace-pre-wrap break-words">{msg.content}</div>
                ) : (
                  <SafeMarkdown content={msg.content} />
                )}

                {!isUser && msg.toolCalls?.length ? (
                  <div className="mt-2 border-t border-line/70 pt-1.5">
                    <button
                      type="button"
                      onClick={() => toggleTrace(msg.id)}
                      className="flex items-center gap-1 text-[10px] text-muted hover:text-ink"
                    >
                      {traceOpen ? (
                        <ChevronDown className="h-3 w-3" />
                      ) : (
                        <ChevronRight className="h-3 w-3" />
                      )}
                      <Database className="h-3 w-3 text-up" />
                      已核查真实账本数据（{msg.toolCalls.length} 次只读查询）
                    </button>
                    {traceOpen ? (
                      <div className="mt-1.5 space-y-1">
                        {msg.toolCalls.map((tc, i) => (
                          <div
                            key={i}
                            className="num rounded bg-canvas px-2 py-1 text-[10px] text-muted"
                          >
                            <strong className="text-ink">{tc.tool}</strong>(
                            {JSON.stringify(tc.args)}) · {tc.resultBytes}B
                          </div>
                        ))}
                      </div>
                    ) : null}
                  </div>
                ) : null}
              </div>
              {!isUser && msg.model ? (
                <span className="num mt-0.5 px-1 text-[10px] text-muted/80">{msg.model}</span>
              ) : null}
            </div>
          );
        })}

        {sending ? (
          <div className="flex items-center gap-2 rounded-lg border border-line bg-elevated/40 px-3 py-2 text-xs text-muted">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-accent-soft" />
            正在查询账本并思考回答…
          </div>
        ) : null}
        <div ref={scrollEndRef} />
      </div>

      {/* 底部输入栏 */}
      <footer className="shrink-0 border-t border-line bg-elevated/40 p-3">
        {localMessages.length > 0 ? (
          <div className="mb-2 flex gap-1.5 overflow-x-auto pb-0.5">
            {QUICK_PROMPTS.slice(0, 3).map((q) => (
              <button
                key={q}
                type="button"
                disabled={sending}
                onClick={() => void handleSend(q)}
                className="shrink-0 rounded border border-line bg-canvas px-2 py-1 text-[10px] text-muted transition-colors hover:border-accent/50 hover:text-ink disabled:opacity-50"
              >
                {q.slice(0, 14)}…
              </button>
            ))}
          </div>
        ) : null}
        <div className="flex items-end gap-2">
          <textarea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void handleSend();
              }
            }}
            rows={2}
            placeholder="提问参数含义、审计某次优化会话过拟合风险…（Enter 发送，Shift+Enter 换行）"
            className="min-h-[42px] max-h-[120px] flex-1 resize-none rounded-md border border-line bg-control px-3 py-2 text-xs text-ink outline-none placeholder:text-muted focus:border-accent focus:ring-2 focus:ring-accent/25"
          />
          <Button
            size="icon"
            className="h-[42px] w-[42px] shrink-0"
            disabled={!input.trim() || sending}
            onClick={() => void handleSend()}
            aria-label="发送消息"
          >
            {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
          </Button>
        </div>
        <div className="mt-1.5 text-center text-[10px] text-muted/80">
          Ctrl/Cmd+J 开关面板 · 严格只读账本与配置 · 无权下单或修改风控红线
        </div>
      </footer>
    </aside>
  );
}
