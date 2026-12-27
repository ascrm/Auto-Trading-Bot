export interface AgentToolCallTrace {
  tool: string;
  args: Record<string, unknown>;
  resultBytes: number;
}

export interface AgentChatMessage {
  id: number;
  threadId: string;
  role: "user" | "assistant" | string;
  content: string;
  toolCalls: AgentToolCallTrace[];
  model: string;
  createdAtTs: number;
}

export interface AgentChatThread {
  threadId: string;
  title: string;
  context: Record<string, unknown>;
  createdAtTs: number;
  updatedAtTs: number;
}

export interface AgentChatContext {
  route?: string;
  sessionId?: string | null;
  symbol?: string | null;
}

export interface AgentChatReply {
  threadId: string;
  userMessage: AgentChatMessage;
  assistantMessage: AgentChatMessage;
}
