import { useState, useRef, useEffect } from 'react';
import {
  FolderOpen,
  ChevronDown,
  Plus,
  Check,
  Pencil,
  Trash2,
  X,
  AlertTriangle,
  Shield,
} from 'lucide-react';
import { useApp } from '../../contexts/AppContext';
import { api, ApiError } from '../../services/api';
import { runTwoStepProjectDeleteDecision } from '../../utils/workspaceAsyncFlows';
import type { Project } from '../../types';

export function ProjectSelector() {
  const { state, switchProject, loadProjects, renameProject, deleteProjectWorkspace } = useApp();
  const [isOpen, setIsOpen] = useState(false);
  const [isCreating, setIsCreating] = useState(false);
  const [newProjectName, setNewProjectName] = useState('');
  const [editingProjectId, setEditingProjectId] = useState<string | null>(null);
  const [editingName, setEditingName] = useState('');
  const [confirmDeleteProject, setConfirmDeleteProject] = useState<Project | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);

  const dropdownRef = useRef<HTMLDivElement>(null);
  const createInputRef = useRef<HTMLInputElement>(null);
  const renameInputRef = useRef<HTMLInputElement>(null);

  const currentProject = state.projects.find((p) => p.id === state.currentProjectId);
  const currentProjectName = currentProject?.name || '选择或新建课题项目';

  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
        setIsOpen(false);
        setIsCreating(false);
        setNewProjectName('');
        setEditingProjectId(null);
        setEditingName('');
        setConfirmDeleteProject(null);
        setActionError(null);
      }
    }

    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  useEffect(() => {
    if (isCreating && createInputRef.current) {
      createInputRef.current.focus();
    }
  }, [isCreating]);

  useEffect(() => {
    if (editingProjectId && renameInputRef.current) {
      renameInputRef.current.focus();
      renameInputRef.current.select();
    }
  }, [editingProjectId]);

  const handleSelectProject = async (projectId: string) => {
    if (editingProjectId || isLoading) return;
    setActionError(null);
    setConfirmDeleteProject(null);
    await switchProject(projectId);
    setIsOpen(false);
  };

  const handleCreateProject = async () => {
    const trimmed = newProjectName.trim();
    if (!trimmed || isLoading) return;

    setIsLoading(true);
    setActionError(null);
    try {
      const newProject = await api.createProject({ name: trimmed });
      await loadProjects();
      await switchProject(newProject.id);
      setNewProjectName('');
      setIsCreating(false);
      setIsOpen(false);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : '新建课题项目失败');
    } finally {
      setIsLoading(false);
    }
  };

  const startRename = (e: React.MouseEvent, project: Project) => {
    e.stopPropagation();
    setConfirmDeleteProject(null);
    setActionError(null);
    setEditingProjectId(project.id);
    setEditingName(project.name);
  };

  const cancelRename = (e?: React.MouseEvent) => {
    e?.stopPropagation();
    setEditingProjectId(null);
    setEditingName('');
  };

  const submitRename = async (e?: React.MouseEvent) => {
    e?.stopPropagation();
    if (!editingProjectId || isLoading) return;
    const trimmed = editingName.trim();
    if (!trimmed) {
      setActionError('课题项目名称不能为空或纯空白字符');
      return;
    }

    setIsLoading(true);
    setActionError(null);
    try {
      await renameProject(editingProjectId, trimmed);
      setEditingProjectId(null);
      setEditingName('');
    } catch (error) {
      setActionError(error instanceof Error ? error.message : '重命名课题项目失败');
    } finally {
      setIsLoading(false);
    }
  };

  const openConfirmDelete = (e: React.MouseEvent, project: Project) => {
    e.stopPropagation();
    setEditingProjectId(null);
    setEditingName('');
    setActionError(null);
    setConfirmDeleteProject(project);
  };

  // Cancel 2-step delete: routed through `runTwoStepProjectDeleteDecision` -> ZERO API calls & ZERO state mutations
  const cancelConfirmDelete = async (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!confirmDeleteProject) return;
    const outcome = await runTwoStepProjectDeleteDecision({
      projects: state.projects,
      targetProject: confirmDeleteProject,
      decision: 'cancel',
      deleteProjectWorkspace,
    });
    setConfirmDeleteProject(outcome.confirmTarget);
    setActionError(outcome.actionError);
  };

  const confirmDelete = async (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!confirmDeleteProject || isLoading) return;

    setIsLoading(true);
    setActionError(null);
    try {
      const outcome = await runTwoStepProjectDeleteDecision({
        projects: state.projects,
        targetProject: confirmDeleteProject,
        decision: 'confirm',
        deleteProjectWorkspace: async (projectId) => {
          try {
            await deleteProjectWorkspace(projectId);
          } catch (error) {
            if (error instanceof ApiError) {
              const extraMeta = [
                error.opId ? `op_id=${error.opId}` : null,
                error.reconciliationStatus ? `status=${error.reconciliationStatus}` : null,
              ]
                .filter(Boolean)
                .join(', ');
              throw new Error(
                `删除未完成 (HTTP ${error.status}${extraMeta ? ` · ${extraMeta}` : ''}): ${error.message}`
              );
            }
            throw error;
          }
        },
      });
      setConfirmDeleteProject(outcome.confirmTarget);
      setActionError(outcome.actionError);
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="relative" ref={dropdownRef}>
      {/* Trigger button */}
      <button
        onClick={() => {
          setIsOpen(!isOpen);
          setActionError(null);
        }}
        className="flex items-center gap-2 px-3 py-1.5 rounded-lg hover:bg-surface transition-colors"
        aria-label="Project Workspace Selector"
      >
        <FolderOpen size={16} className="text-primary" />
        <span className="text-sm font-medium text-foreground max-w-[220px] truncate">
          {currentProjectName}
        </span>
        <ChevronDown
          size={14}
          className={`text-muted transition-transform duration-200 ${isOpen ? 'rotate-180' : ''}`}
        />
      </button>

      {/* Dropdown menu */}
      {isOpen && (
        <div className="absolute top-full left-0 mt-1 w-80 bg-background border border-border rounded-lg shadow-xl z-50 py-1">
          {/* Error Banner (non-204 / quarantine / validation error) */}
          {actionError && (
            <div
              role="alert"
              className="mx-2 my-1.5 p-2.5 rounded-md bg-red-50 border border-red-200 text-red-800 text-xs flex items-start gap-2"
            >
              <AlertTriangle size={14} className="text-red-600 shrink-0 mt-0.5" />
              <div className="flex-1 break-words">{actionError}</div>
              <button
                onClick={() => setActionError(null)}
                className="text-red-500 hover:text-red-700"
                aria-label="Dismiss project error"
              >
                <X size={12} />
              </button>
            </div>
          )}

          {/* 2-Step Confirm Delete Card */}
          {confirmDeleteProject && (
            <div className="mx-2 my-1.5 p-3 rounded-md bg-amber-50 border border-amber-300 text-xs space-y-2">
              <div className="font-semibold text-amber-950 flex items-center gap-1.5">
                <AlertTriangle size={14} className="text-amber-600 shrink-0" />
                <span className="truncate">确认删除「{confirmDeleteProject.name}」？</span>
              </div>
              <p className="text-amber-900 leading-relaxed">
                将通过三阶段可恢复清理一并移除该课题下的{' '}
                <strong>{confirmDeleteProject.dataset_count ?? 0}</strong> 个数据集、{' '}
                <strong>{confirmDeleteProject.script_count ?? 0}</strong> 个转换脚本与{' '}
                <strong>{confirmDeleteProject.conversation_count ?? 0}</strong> 条历史会话。
              </p>
              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  onClick={cancelConfirmDelete}
                  disabled={isLoading}
                  className="px-2.5 py-1 rounded border border-border bg-white text-foreground hover:bg-surface transition-colors"
                >
                  取消
                </button>
                <button
                  type="button"
                  onClick={confirmDelete}
                  disabled={isLoading}
                  className="px-2.5 py-1 rounded bg-red-600 text-white hover:bg-red-700 disabled:opacity-50 transition-colors"
                >
                  {isLoading ? '删除中...' : '确认删除'}
                </button>
              </div>
            </div>
          )}

          {/* New project button/input */}
          {isCreating ? (
            <div className="px-2 py-1.5">
              <div className="flex items-center gap-1.5">
                <input
                  ref={createInputRef}
                  type="text"
                  value={newProjectName}
                  onChange={(e) => setNewProjectName(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      void handleCreateProject();
                    } else if (e.key === 'Escape') {
                      setIsCreating(false);
                      setNewProjectName('');
                    }
                  }}
                  placeholder="输入新课题名称..."
                  className="
                    flex-1 h-8 px-2 text-sm
                    bg-surface border border-border rounded-md
                    placeholder:text-muted
                    focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary/20
                  "
                  disabled={isLoading}
                />
                <button
                  type="button"
                  onClick={handleCreateProject}
                  disabled={!newProjectName.trim() || isLoading}
                  className="p-1.5 rounded-md text-primary hover:bg-primary/10 disabled:opacity-50"
                  title="确认新建"
                >
                  <Check size={15} />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setIsCreating(false);
                    setNewProjectName('');
                  }}
                  disabled={isLoading}
                  className="p-1.5 rounded-md text-muted hover:bg-surface"
                  title="取消新建"
                >
                  <X size={15} />
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              onClick={() => {
                setIsCreating(true);
                setConfirmDeleteProject(null);
                setEditingProjectId(null);
              }}
              className="
                w-full flex items-center gap-2 px-3 py-2
                text-sm text-primary
                hover:bg-surface transition-colors
              "
            >
              <Plus size={16} />
              <span>新建课题项目 (New Project)</span>
            </button>
          )}

          {state.projects.length > 0 && <div className="h-px bg-border my-1" />}

          {/* Project list */}
          <div className="max-h-64 overflow-y-auto">
            {state.projects.map((project) => {
              const isCurrent = project.id === state.currentProjectId;
              const isEditing = editingProjectId === project.id;

              if (isEditing) {
                return (
                  <div
                    key={project.id}
                    className="flex items-center gap-1.5 px-2.5 py-1.5 bg-surface/60"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <input
                      ref={renameInputRef}
                      type="text"
                      value={editingName}
                      onChange={(e) => setEditingName(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          void submitRename();
                        } else if (e.key === 'Escape') {
                          cancelRename();
                        }
                      }}
                      className="flex-1 h-7 px-2 text-xs bg-white border border-primary rounded focus:outline-none"
                      disabled={isLoading}
                      aria-label="Rename project input"
                    />
                    <button
                      type="button"
                      onClick={submitRename}
                      disabled={!editingName.trim() || isLoading}
                      className="p-1 rounded text-primary hover:bg-primary/10 disabled:opacity-40"
                      title="保存名称"
                    >
                      <Check size={14} />
                    </button>
                    <button
                      type="button"
                      onClick={cancelRename}
                      disabled={isLoading}
                      className="p-1 rounded text-muted hover:bg-border/50"
                      title="取消重命名"
                    >
                      <X size={14} />
                    </button>
                  </div>
                );
              }

              return (
                <div
                  key={project.id}
                  onClick={() => void handleSelectProject(project.id)}
                  className="
                    w-full flex items-center gap-2 px-3 py-2
                    text-sm text-foreground
                    hover:bg-surface transition-colors cursor-pointer group
                  "
                >
                  {isCurrent ? (
                    <Check size={14} className="text-primary shrink-0" />
                  ) : (
                    <span className="w-[14px] shrink-0" />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium">{project.name}</div>
                    <div className="text-[11px] text-muted">
                      {project.dataset_count ?? 0} 表 · {project.script_count ?? 0} 脚本 ·{' '}
                      {project.conversation_count ?? 0} 会话
                    </div>
                  </div>
                  <div className="flex items-center gap-0.5 opacity-80 group-hover:opacity-100">
                    <button
                      type="button"
                      onClick={(e) => startRename(e, project)}
                      className="p-1 rounded text-muted hover:text-primary hover:bg-primary/10 transition-colors"
                      title={`重命名 ${project.name}`}
                      aria-label={`Rename ${project.name}`}
                    >
                      <Pencil size={13} />
                    </button>
                    <button
                      type="button"
                      onClick={(e) => openConfirmDelete(e, project)}
                      className="p-1 rounded text-muted hover:text-red-600 hover:bg-red-50 transition-colors"
                      title={`删除 ${project.name}`}
                      aria-label={`Delete ${project.name}`}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>
              );
            })}

            {state.projects.length === 0 && !isCreating && (
              <div className="px-3 py-4 text-center text-sm text-muted">
                暂无课题项目，请先新建
              </div>
            )}
          </div>

          {/* Explicit same-instance workspace scope notice */}
          <div className="mt-1 pt-1.5 px-3 pb-1 border-t border-border text-[10px] text-muted flex items-start gap-1.5 leading-snug">
            <Shield size={11} className="shrink-0 mt-0.5 text-primary/80" />
            <span>
              同一实例内按 <code className="font-mono">project_id</code> 课题工作区隔离（非多租户/公网共享）
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
