import { useMemo, useState } from "react";
import { ArrowDown, ArrowUp, Check, Pencil, Plus, Trash2, X } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useWatchlistStore } from "@/stores/useWatchlistStore";
import type { TagColorKey, WatchlistTag } from "@/types/market";
import { TAG_COLOR_OPTIONS, TAG_COLOR_STYLES } from "@/utils/tagColors";
import { cn } from "@/utils/cn";

interface TagManagerDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function TagManagerDialog({ open, onOpenChange }: TagManagerDialogProps) {
  const tags = useWatchlistStore((s) => s.tags);
  const items = useWatchlistStore((s) => s.items);
  const createTag = useWatchlistStore((s) => s.createTag);
  const updateTag = useWatchlistStore((s) => s.updateTag);
  const moveTag = useWatchlistStore((s) => s.moveTag);
  const deleteTag = useWatchlistStore((s) => s.deleteTag);

  const [newName, setNewName] = useState("");
  const [newColor, setNewColor] = useState<TagColorKey>("blue");
  const [createError, setCreateError] = useState("");

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editError, setEditError] = useState("");
  const [colorPickerId, setColorPickerId] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<WatchlistTag | null>(null);

  const tagCounts = useMemo(() => {
    const map = new Map<string, number>();
    for (const item of items) {
      for (const tid of item.tagIds) {
        map.set(tid, (map.get(tid) ?? 0) + 1);
      }
    }
    return map;
  }, [items]);

  const handleCreate = () => {
    const res = createTag(newName, newColor);
    if (!res.ok) {
      setCreateError(res.error ?? "创建失败");
      return;
    }
    setNewName("");
    setCreateError("");
    setNewColor(TAG_COLOR_OPTIONS[(tags.length + 1) % TAG_COLOR_OPTIONS.length]);
    toast.success(`已创建标签「${res.tag?.name}」`);
  };

  const startEdit = (tag: WatchlistTag) => {
    setEditingId(tag.id);
    setEditName(tag.name);
    setEditError("");
  };

  const saveEdit = () => {
    if (!editingId) return;
    const res = updateTag(editingId, { name: editName });
    if (!res.ok) {
      setEditError(res.error ?? "重命名失败");
      return;
    }
    setEditingId(null);
    setEditError("");
  };

  const confirmDelete = () => {
    if (!pendingDelete) return;
    const name = pendingDelete.name;
    deleteTag(pendingDelete.id);
    setPendingDelete(null);
    toast.info(`已删除标签「${name}」（关联自选币种已保留）`);
  };

  return (
    <>
      <Dialog
        open={open}
        onOpenChange={(next) => {
          onOpenChange(next);
          if (!next) {
            setEditingId(null);
            setColorPickerId(null);
            setCreateError("");
            setEditError("");
          }
        }}
      >
        <DialogContent className="w-[min(92vw,520px)]">
          <DialogHeader>
            <DialogTitle>自选标签管理</DialogTitle>
            <DialogDescription>
              同一币种可归属多个分类标签。删除标签仅移除分类关系，不会删除已收藏币种。
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-3">
            {/* 新建标签区 */}
            <div className="rounded border border-line bg-canvas p-3 space-y-2">
              <div className="flex items-center gap-2">
                <Input
                  value={newName}
                  onChange={(e) => {
                    setNewName(e.target.value);
                    if (createError) setCreateError("");
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      handleCreate();
                    }
                  }}
                  placeholder="输入新标签名（1–12 字符）"
                  className={cn("h-8 flex-1 text-xs", createError && "border-down")}
                />
                <Button size="sm" onClick={handleCreate}>
                  <Plus className="h-3.5 w-3.5" />
                  新建标签
                </Button>
              </div>
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-xs text-muted">配色</span>
                  {TAG_COLOR_OPTIONS.map((colorKey) => {
                    const style = TAG_COLOR_STYLES[colorKey];
                    const active = newColor === colorKey;
                    return (
                      <button
                        key={colorKey}
                        type="button"
                        aria-label={`选择${style.label}`}
                        title={style.label}
                        onClick={() => setNewColor(colorKey)}
                        className={cn(
                          "h-4 w-4 rounded-full transition-transform",
                          style.dot,
                          active ? "ring-2 ring-offset-2 ring-offset-canvas scale-110 " + style.ring : "opacity-75 hover:opacity-100"
                        )}
                      />
                    );
                  })}
                </div>
                <span className="num text-[11px] text-muted">{newName.trim().length}/12</span>
              </div>
              {createError ? <p className="text-xs text-down">{createError}</p> : null}
            </div>

            {/* 现有标签列表 */}
            <div className="max-h-[320px] overflow-y-auto rounded border border-line bg-canvas divide-y divide-line/60">
              {tags.length === 0 ? (
                <div className="py-8 text-center text-xs text-muted">
                  暂无分类标签，在上方创建一个开始整理自选池
                </div>
              ) : (
                tags.map((tag, idx) => {
                  const style = TAG_COLOR_STYLES[tag.color];
                  const isEditing = editingId === tag.id;
                  const count = tagCounts.get(tag.id) ?? 0;

                  return (
                    <div key={tag.id} className="px-3 py-2 space-y-1.5">
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0 flex-1">
                          <button
                            type="button"
                            title="切换标签颜色"
                            onClick={() =>
                              setColorPickerId((prev) => (prev === tag.id ? null : tag.id))
                            }
                            className={cn(
                              "h-3.5 w-3.5 shrink-0 rounded-full ring-offset-1 ring-offset-canvas hover:ring-2",
                              style.dot,
                              style.ring
                            )}
                          />
                          {isEditing ? (
                            <div className="flex flex-1 items-center gap-1">
                              <Input
                                value={editName}
                                autoFocus
                                onChange={(e) => {
                                  setEditName(e.target.value);
                                  if (editError) setEditError("");
                                }}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter") {
                                    e.preventDefault();
                                    saveEdit();
                                  } else if (e.key === "Escape") {
                                    setEditingId(null);
                                    setEditError("");
                                  }
                                }}
                                className={cn("h-7 text-xs", editError && "border-down")}
                              />
                              <Button variant="ghost" size="icon" className="h-7 w-7" onClick={saveEdit}>
                                <Check className="h-3.5 w-3.5 text-up" />
                              </Button>
                              <Button
                                variant="ghost"
                                size="icon"
                                className="h-7 w-7"
                                onClick={() => {
                                  setEditingId(null);
                                  setEditError("");
                                }}
                              >
                                <X className="h-3.5 w-3.5" />
                              </Button>
                            </div>
                          ) : (
                            <>
                              <span
                                className={cn(
                                  "truncate rounded border px-2 py-0.5 text-xs font-medium",
                                  style.pill
                                )}
                              >
                                {tag.name}
                              </span>
                              <span className="num shrink-0 text-[11px] text-muted">
                                {count} 币
                              </span>
                            </>
                          )}
                        </div>

                        {!isEditing ? (
                          <div className="flex items-center gap-0.5 shrink-0">
                            <Button
                              variant="ghost"
                              size="icon"
                              className="h-7 w-7"
                              title="上移"
                              disabled={idx === 0}
                              onClick={() => moveTag(tag.id, "up")}
                            >
                              <ArrowUp className="h-3.5 w-3.5" />
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              className="h-7 w-7"
                              title="下移"
                              disabled={idx === tags.length - 1}
                              onClick={() => moveTag(tag.id, "down")}
                            >
                              <ArrowDown className="h-3.5 w-3.5" />
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              className="h-7 w-7"
                              title="重命名"
                              onClick={() => startEdit(tag)}
                            >
                              <Pencil className="h-3.5 w-3.5" />
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              className="h-7 w-7 text-muted hover:text-down"
                              title="删除标签"
                              onClick={() => setPendingDelete(tag)}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                            </Button>
                          </div>
                        ) : null}
                      </div>

                      {isEditing && editError ? (
                        <p className="pl-5 text-[11px] text-down">{editError}</p>
                      ) : null}

                      {colorPickerId === tag.id ? (
                        <div className="flex items-center gap-2 pl-5 pt-0.5">
                          <span className="text-[11px] text-muted">换色:</span>
                          {TAG_COLOR_OPTIONS.map((cKey) => {
                            const cs = TAG_COLOR_STYLES[cKey];
                            return (
                              <button
                                key={cKey}
                                type="button"
                                title={cs.label}
                                onClick={() => {
                                  updateTag(tag.id, { color: cKey });
                                  setColorPickerId(null);
                                }}
                                className={cn(
                                  "h-4 w-4 rounded-full",
                                  cs.dot,
                                  tag.color === cKey && "ring-2 ring-offset-1 ring-offset-canvas " + cs.ring
                                )}
                              />
                            );
                          })}
                        </div>
                      ) : null}
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={pendingDelete !== null} onOpenChange={(o) => !o && setPendingDelete(null)}>
        <DialogContent className="border-warn/50 w-[min(92vw,420px)]">
          <DialogHeader>
            <DialogTitle>确认删除标签</DialogTitle>
            <DialogDescription>
              {pendingDelete
                ? `删除标签【${pendingDelete.name}】仅移除分类关系，该标签下的 ${tagCounts.get(pendingDelete.id) ?? 0} 个自选币种不会被删除。`
                : ""}
            </DialogDescription>
          </DialogHeader>
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setPendingDelete(null)}>
              取消
            </Button>
            <Button variant="sell" onClick={confirmDelete}>
              确认删除
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
