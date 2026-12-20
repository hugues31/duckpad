import {
  Boxes,
  Check,
  ChevronRight,
  Layers,
  Loader2,
  Search,
  X,
} from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { api, send } from "./api";
import { NodeIcon } from "./CanvasNode";
import { countLabel, useT, type Translate } from "./i18n";
import {
  filterLibraryProjects,
  filterProjectItems,
  groupLibraryProjects,
  libraryIconCategory,
  libraryItemKey,
  libraryItemLanguage,
  libraryItemName,
  type LibraryItem,
  type LibraryKindFilter,
  type LibraryProject,
  type ProjectMatch,
} from "./library";
import { Modal } from "./modals";
import { colorClass } from "./nodeAppearance";
import { toast } from "./toasts";
import type { Snapshot } from "./types";
import { useApiResource } from "./useApiResource";
import { useAsyncAction } from "./useAsyncAction";
import { useWorktree } from "./worktree";

const MATCH_PREVIEW_LIMIT = 3;

function projectSummary(project: LibraryProject, t: Translate) {
  return [
    project.componentCount
      ? countLabel(
          t,
          project.componentCount,
          "libraryComponentOne",
          "libraryComponentCount",
        )
      : "",
    project.templateCount
      ? countLabel(
          t,
          project.templateCount,
          "libraryTemplateOne",
          "libraryTemplateCount",
        )
      : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

function itemSummary(item: LibraryItem, t: Translate) {
  const language = libraryItemLanguage(item);
  if (item.kind === "components") {
    return [
      t("component"),
      item.node_count !== undefined
        ? countLabel(t, item.node_count, "libraryNodeOne", "libraryNodeCount")
        : "",
      language === "python" ? t("python") : "",
    ]
      .filter(Boolean)
      .join(" · ");
  }
  return `${t("template")} · ${t(language)}`;
}

function matchPreview(items: LibraryItem[], t: Translate) {
  const names = items
    .slice(0, MATCH_PREVIEW_LIMIT)
    .map((item) => libraryItemName(item, t))
    .join(", ");
  const extra = items.length - MATCH_PREVIEW_LIMIT;
  const summary =
    extra > 0
      ? `${names} ${t("libraryMoreMatches").replace("{count}", extra.toLocaleString())}`
      : names;
  return t("libraryMatchingNodes").replace("{names}", summary);
}

/**
 * Two-step browser for importing reusable templates and components from other
 * projects: choose a source project first, then search, inspect and import one
 * or more definitions from it.
 */
export function LibraryBrowser({
  currentProject,
  pythonEnabled,
  items,
  loading,
  loadError,
  onReload,
  onImport,
  onClose,
}: {
  currentProject: string;
  pythonEnabled: boolean;
  items: LibraryItem[];
  loading: boolean;
  loadError: string;
  onReload: () => void;
  onImport: (item: LibraryItem) => Promise<void>;
  onClose: () => void;
}) {
  const t = useT();
  const projectListId = useId();
  const nodeListId = useId();
  const projectSearchRef = useRef<HTMLInputElement>(null);
  const nodeSearchRef = useRef<HTMLInputElement>(null);
  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(
    null,
  );
  // Anchor Step 1 on the project the user just came back from.
  const [lastProjectId, setLastProjectId] = useState<string | null>(null);
  const [projectQuery, setProjectQuery] = useState("");
  const [projectMoved, setProjectMoved] = useState<{
    query: string;
    index: number;
  }>();
  const [nodeQuery, setNodeQuery] = useState("");
  const [kindFilter, setKindFilter] = useState<LibraryKindFilter>("all");
  const [selectedItemKey, setSelectedItemKey] = useState<string | null>(null);
  const [importedCounts, setImportedCounts] = useState<Record<string, number>>(
    {},
  );
  const { pending, error, setError, run } = useAsyncAction();
  // A double click must not import two copies.
  const importing = useRef(false);

  const projects = useMemo(
    () => groupLibraryProjects(items, currentProject, t),
    [items, currentProject, t],
  );
  const projectMatches = useMemo(
    () => filterLibraryProjects(projects, projectQuery, t),
    [projects, projectQuery, t],
  );
  const selectedProject = useMemo(
    () => projects.find((project) => project.id === selectedProjectId) ?? null,
    [projects, selectedProjectId],
  );
  const filteredItems = useMemo(
    () =>
      selectedProject
        ? filterProjectItems(selectedProject.items, nodeQuery, kindFilter, t)
        : [],
    [selectedProject, nodeQuery, kindFilter, t],
  );
  const selectedItemIndex = useMemo(() => {
    if (!filteredItems.length) return -1;
    const found = selectedItemKey
      ? filteredItems.findIndex(
          (item) => libraryItemKey(item) === selectedItemKey,
        )
      : -1;
    return found >= 0 ? found : 0;
  }, [filteredItems, selectedItemKey]);
  const selectedItem =
    selectedItemIndex >= 0 ? filteredItems[selectedItemIndex] : null;

  const anchoredProjectIndex = lastProjectId
    ? projectMatches.findIndex((match) => match.project.id === lastProjectId)
    : -1;
  const activeProjectIndex = projectMatches.length
    ? Math.min(
        projectMoved?.query === projectQuery
          ? projectMoved.index
          : Math.max(0, anchoredProjectIndex),
        projectMatches.length - 1,
      )
    : -1;

  // Move focus between steps without stealing initial modal autofocus.
  const previousProject = useRef<string | null>(null);
  useEffect(() => {
    if (previousProject.current === selectedProjectId) return;
    previousProject.current = selectedProjectId;
    if (selectedProjectId) nodeSearchRef.current?.focus();
    else projectSearchRef.current?.focus();
  }, [selectedProjectId]);

  useEffect(() => {
    if (selectedProject) {
      if (selectedItemIndex >= 0) {
        document
          .getElementById(`${nodeListId}-${selectedItemIndex}`)
          ?.scrollIntoView?.({ block: "nearest" });
      }
    } else if (activeProjectIndex >= 0) {
      document
        .getElementById(`${projectListId}-${activeProjectIndex}`)
        ?.scrollIntoView?.({ block: "nearest" });
    }
  }, [
    selectedProject,
    selectedItemIndex,
    activeProjectIndex,
    nodeListId,
    projectListId,
  ]);

  const totalImported = useMemo(
    () => Object.values(importedCounts).reduce((sum, count) => sum + count, 0),
    [importedCounts],
  );

  const openProject = (match: ProjectMatch) => {
    const trimmed = projectQuery.trim();
    const carrySearch =
      !!trimmed && !match.nameMatches && match.matchingItems.length > 0;
    setSelectedProjectId(match.project.id);
    setLastProjectId(match.project.id);
    setNodeQuery(carrySearch ? trimmed : "");
    setKindFilter("all");
    setSelectedItemKey(
      carrySearch ? libraryItemKey(match.matchingItems[0]) : null,
    );
    setError("");
  };

  const backToProjects = () => {
    if (selectedProject) setLastProjectId(selectedProject.id);
    setSelectedProjectId(null);
    setProjectMoved(undefined);
    setError("");
  };

  const handleImport = async (item: LibraryItem) => {
    if (importing.current) return;
    importing.current = true;
    try {
      const ok = await run(() => onImport(item));
      if (ok) {
        const key = libraryItemKey(item);
        setImportedCounts((current) => ({
          ...current,
          [key]: (current[key] ?? 0) + 1,
        }));
        toast.success(t("importComplete"));
      }
    } finally {
      importing.current = false;
    }
  };

  const projectImportedCount = (project: LibraryProject) =>
    project.items.reduce(
      (sum, item) => sum + (importedCounts[libraryItemKey(item)] ?? 0),
      0,
    );

  const hasBothKinds =
    !!selectedProject &&
    selectedProject.componentCount > 0 &&
    selectedProject.templateCount > 0;

  const groupedItems = useMemo(() => {
    if (!filteredItems.length) return [];
    const components = filteredItems
      .map((item, index) => ({ item, index }))
      .filter(({ item }) => item.kind === "components");
    const templates = filteredItems
      .map((item, index) => ({ item, index }))
      .filter(({ item }) => item.kind === "templates");
    if (kindFilter === "all" && components.length && templates.length) {
      return [
        { kind: "components" as const, entries: components },
        { kind: "templates" as const, entries: templates },
      ];
    }
    return [
      {
        kind: null,
        entries: filteredItems.map((item, index) => ({ item, index })),
      },
    ];
  }, [filteredItems, kindFilter]);

  const selectedKey = selectedItem ? libraryItemKey(selectedItem) : "";
  const selectedImportedCount = selectedKey
    ? (importedCounts[selectedKey] ?? 0)
    : 0;
  const selectedLanguage = selectedItem
    ? libraryItemLanguage(selectedItem)
    : "sql";

  return (
    <Modal title={t("library")} onClose={onClose} wide>
      <div className="library-browser">
        <p className="muted library-hint">{t("importHint")}</p>
        {loading ? (
          <div className="library-status" role="status">
            <Loader2 size={16} className="spin" aria-hidden="true" />
            <span>{t("loading")}</span>
          </div>
        ) : loadError ? (
          <div className="library-status">
            <div className="notice error" role="alert">
              {loadError}
            </div>
            <button
              type="button"
              className="button secondary small"
              onClick={onReload}
            >
              {t("retry")}
            </button>
          </div>
        ) : !projects.length ? (
          <div className="library-status library-empty">
            <Boxes size={24} aria-hidden="true" />
            <strong>{t("emptyLibrary")}</strong>
            <p className="muted">{t("libraryEmptyHint")}</p>
          </div>
        ) : (
          <>
            <nav className="resource-path" aria-label={t("browsePath")}>
              <span>
                <button
                  type="button"
                  aria-current={!selectedProject ? "location" : undefined}
                  disabled={!selectedProject}
                  onClick={backToProjects}
                >
                  <Layers size={13} aria-hidden="true" />
                  {t("projects")}
                  {!selectedProject && (
                    <span className="counter">{projects.length}</span>
                  )}
                </button>
              </span>
              {selectedProject && (
                <span>
                  <ChevronRight size={13} aria-hidden="true" />
                  <button type="button" aria-current="location" disabled>
                    {selectedProject.name}
                    <span className="counter">
                      {selectedProject.items.length}
                    </span>
                  </button>
                </span>
              )}
            </nav>

            {!selectedProject ? (
              <>
                <div className="search library-search">
                  <Search size={15} aria-hidden="true" />
                  <input
                    ref={projectSearchRef}
                    data-autofocus
                    role="combobox"
                    aria-label={t("librarySearchProjects")}
                    aria-expanded="true"
                    aria-controls={projectListId}
                    aria-autocomplete="list"
                    aria-activedescendant={
                      activeProjectIndex >= 0
                        ? `${projectListId}-${activeProjectIndex}`
                        : undefined
                    }
                    maxLength={200}
                    placeholder={t("librarySearchProjects")}
                    value={projectQuery}
                    onChange={(event) => setProjectQuery(event.target.value)}
                    onKeyDown={(event) => {
                      if (
                        event.key === "ArrowDown" ||
                        event.key === "ArrowUp"
                      ) {
                        event.preventDefault();
                        if (projectMatches.length) {
                          setProjectMoved({
                            query: projectQuery,
                            index:
                              (activeProjectIndex +
                                (event.key === "ArrowDown" ? 1 : -1) +
                                projectMatches.length) %
                              projectMatches.length,
                          });
                        }
                      } else if (
                        event.key === "Enter" &&
                        activeProjectIndex >= 0
                      ) {
                        event.preventDefault();
                        openProject(projectMatches[activeProjectIndex]);
                      }
                    }}
                  />
                  {projectQuery && (
                    <button
                      type="button"
                      className="icon library-clear"
                      aria-label={t("clearSearch")}
                      title={t("clearSearch")}
                      onClick={() => {
                        setProjectQuery("");
                        projectSearchRef.current?.focus();
                      }}
                    >
                      <X size={14} />
                    </button>
                  )}
                </div>

                <div
                  id={projectListId}
                  role="listbox"
                  aria-label={t("projects")}
                  className="library-projects"
                >
                  {projectMatches.length ? (
                    projectMatches.map((match, index) => {
                      const imported = projectImportedCount(match.project);
                      return (
                        <button
                          key={match.project.id}
                          id={`${projectListId}-${index}`}
                          type="button"
                          role="option"
                          aria-selected={index === activeProjectIndex}
                          tabIndex={-1}
                          className="library-project-row"
                          onPointerMove={() => {
                            if (index !== activeProjectIndex) {
                              setProjectMoved({ query: projectQuery, index });
                            }
                          }}
                          onMouseDown={(event) => event.preventDefault()}
                          onClick={() => openProject(match)}
                        >
                          <span
                            className="library-project-icon"
                            aria-hidden="true"
                          >
                            <Layers size={16} />
                          </span>
                          <span className="library-project-main">
                            <strong>{match.project.name}</strong>
                            <small>{projectSummary(match.project, t)}</small>
                            {match.matchingItems.length > 0 && (
                              <small className="library-match-preview">
                                {matchPreview(match.matchingItems, t)}
                              </small>
                            )}
                          </span>
                          {imported > 0 && (
                            <span className="badge valid">
                              <Check size={12} aria-hidden="true" />
                              {countLabel(
                                t,
                                imported,
                                "libraryImportedOne",
                                "libraryImportedCount",
                              )}
                            </span>
                          )}
                          <ChevronRight
                            size={15}
                            className="library-chevron"
                            aria-hidden="true"
                          />
                        </button>
                      );
                    })
                  ) : (
                    <div className="library-status" role="status">
                      <p>{t("noSearchResults")}</p>
                      <button
                        type="button"
                        className="text-button"
                        onClick={() => {
                          setProjectQuery("");
                          projectSearchRef.current?.focus();
                        }}
                      >
                        {t("clearSearch")}
                      </button>
                    </div>
                  )}
                </div>
              </>
            ) : (
              <>
                <div className="library-toolbar">
                  <div className="search library-search">
                    <Search size={15} aria-hidden="true" />
                    <input
                      ref={nodeSearchRef}
                      role="combobox"
                      aria-label={t("librarySearchNodes")}
                      aria-expanded="true"
                      aria-controls={nodeListId}
                      aria-autocomplete="list"
                      aria-activedescendant={
                        selectedItemIndex >= 0
                          ? `${nodeListId}-${selectedItemIndex}`
                          : undefined
                      }
                      maxLength={200}
                      placeholder={t("librarySearchNodes")}
                      value={nodeQuery}
                      onChange={(event) => {
                        setNodeQuery(event.target.value);
                        setError("");
                      }}
                      onKeyDown={(event) => {
                        if (
                          event.key === "ArrowDown" ||
                          event.key === "ArrowUp"
                        ) {
                          event.preventDefault();
                          if (filteredItems.length) {
                            const next =
                              (selectedItemIndex +
                                (event.key === "ArrowDown" ? 1 : -1) +
                                filteredItems.length) %
                              filteredItems.length;
                            setSelectedItemKey(
                              libraryItemKey(filteredItems[next]),
                            );
                            setError("");
                          }
                        } else if (event.key === "Backspace" && !nodeQuery) {
                          event.preventDefault();
                          backToProjects();
                        }
                      }}
                    />
                    {nodeQuery && (
                      <button
                        type="button"
                        className="icon library-clear"
                        aria-label={t("clearSearch")}
                        title={t("clearSearch")}
                        onClick={() => {
                          setNodeQuery("");
                          nodeSearchRef.current?.focus();
                        }}
                      >
                        <X size={14} />
                      </button>
                    )}
                  </div>
                  {hasBothKinds && (
                    <div
                      className="library-filters"
                      role="group"
                      aria-label={t("libraryFilterKind")}
                    >
                      {(
                        [
                          ["all", t("all"), selectedProject.items.length],
                          [
                            "components",
                            t("components"),
                            selectedProject.componentCount,
                          ],
                          [
                            "templates",
                            t("templates"),
                            selectedProject.templateCount,
                          ],
                        ] as const
                      ).map(([kind, label, count]) => (
                        <button
                          key={kind}
                          type="button"
                          className="library-filter"
                          aria-pressed={kindFilter === kind}
                          onClick={() => {
                            setKindFilter(kind);
                            setError("");
                          }}
                        >
                          {label}
                          <span className="counter">{count}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <div className="library-split">
                  <div
                    id={nodeListId}
                    role="listbox"
                    aria-label={selectedProject.name}
                    className="library-items"
                  >
                    {filteredItems.length ? (
                      groupedItems.map((group) => {
                        const rows = group.entries.map(({ item, index }) => {
                          const key = libraryItemKey(item);
                          const name = libraryItemName(item, t);
                          const imported = importedCounts[key] ?? 0;
                          const isSelected = index === selectedItemIndex;
                          return (
                            <button
                              key={key}
                              id={`${nodeListId}-${index}`}
                              type="button"
                              role="option"
                              aria-selected={isSelected}
                              tabIndex={-1}
                              className="library-item-row"
                              onMouseDown={(event) => event.preventDefault()}
                              onClick={() => {
                                setSelectedItemKey(key);
                                setError("");
                              }}
                            >
                              <span
                                className={`palette-icon ${libraryIconCategory(item)} ${item.kind === "templates" ? colorClass(item.color) : ""}`}
                                aria-hidden="true"
                              >
                                <NodeIcon
                                  kind={
                                    item.kind === "components"
                                      ? "component"
                                      : item.id
                                  }
                                  icon={item.icon}
                                  size={16}
                                />
                              </span>
                              <span className="library-item-main">
                                <strong>{name}</strong>
                                <small>{itemSummary(item, t)}</small>
                              </span>
                              {imported > 0 && (
                                <Check
                                  size={14}
                                  className="library-imported-mark"
                                  aria-label={t("libraryImported")}
                                />
                              )}
                            </button>
                          );
                        });
                        if (!group.kind) return rows;
                        const heading = t(group.kind);
                        return (
                          <div
                            key={group.kind}
                            role="group"
                            aria-label={heading}
                            className="library-group"
                          >
                            <div
                              className="library-group-heading"
                              role="presentation"
                            >
                              {heading}
                            </div>
                            {rows}
                          </div>
                        );
                      })
                    ) : (
                      <div className="library-status" role="status">
                        <p>{t("noSearchResults")}</p>
                        <button
                          type="button"
                          className="text-button"
                          onClick={() => {
                            setNodeQuery("");
                            setKindFilter("all");
                            nodeSearchRef.current?.focus();
                          }}
                        >
                          {t("libraryResetFilters")}
                        </button>
                      </div>
                    )}
                  </div>

                  <section
                    className="library-detail"
                    aria-label={t("nodeTypeDetails")}
                  >
                    {selectedItem ? (
                      <>
                        <div className="library-detail-header">
                          <span
                            className={`kind-icon ${selectedItem.node_kind ?? (selectedItem.kind === "components" ? "component" : "transform")} ${selectedItem.kind === "templates" ? colorClass(selectedItem.color) : ""}`}
                            aria-hidden="true"
                          >
                            <NodeIcon
                              kind={
                                selectedItem.kind === "components"
                                  ? "component"
                                  : selectedItem.id
                              }
                              icon={selectedItem.icon}
                              size={18}
                            />
                          </span>
                          <div className="library-detail-title">
                            <h3>{libraryItemName(selectedItem, t)}</h3>
                            <small className="muted">
                              {itemSummary(selectedItem, t)}
                            </small>
                          </div>
                          {selectedImportedCount > 0 && (
                            <span className="badge valid">
                              <Check size={12} aria-hidden="true" />
                              {selectedImportedCount > 1
                                ? `${t("libraryImported")} (${selectedImportedCount})`
                                : t("libraryImported")}
                            </span>
                          )}
                        </div>

                        {selectedLanguage === "python" && !pythonEnabled && (
                          <p className="notice warning library-python-warning">
                            {t("libraryPythonDisabledHint")}
                          </p>
                        )}

                        <div className="library-detail-body">
                          <section aria-label={t("description")}>
                            <h4>{t("description")}</h4>
                            <p
                              className={
                                selectedItem.description
                                  ? "palette-description"
                                  : "muted small"
                              }
                            >
                              {selectedItem.description ||
                                t("noNodeDescription")}
                            </p>
                          </section>

                          <section aria-label={t("inputs")}>
                            <h4>
                              {t("inputs")}{" "}
                              <span className="counter">
                                {(selectedItem.inputs ?? []).length}
                              </span>
                            </h4>
                            {selectedItem.inputs?.length ? (
                              <ul className="palette-ports">
                                {selectedItem.inputs.map((port) => (
                                  <li key={port}>
                                    <code>{port}</code>
                                  </li>
                                ))}
                              </ul>
                            ) : (
                              <p className="muted small">{t("noNodeInputs")}</p>
                            )}
                          </section>

                          <section aria-label={t("outputs")}>
                            <h4>
                              {t("outputs")}{" "}
                              <span className="counter">
                                {(selectedItem.outputs ?? []).length}
                              </span>
                            </h4>
                            {selectedItem.outputs?.length ? (
                              <ul className="palette-ports">
                                {selectedItem.outputs.map((port) => (
                                  <li key={port}>
                                    <code>{port}</code>
                                  </li>
                                ))}
                              </ul>
                            ) : (
                              <p className="muted small">
                                {t("noNodeOutputs")}
                              </p>
                            )}
                          </section>

                          <section aria-label={t("parameters")}>
                            <h4>
                              {t("parameters")}{" "}
                              <span className="counter">
                                {(selectedItem.parameters ?? []).length}
                              </span>
                            </h4>
                            {selectedItem.parameters?.length ? (
                              <ul className="palette-ports library-parameter-chips">
                                {selectedItem.parameters.map((parameter) => (
                                  <li key={parameter.name}>
                                    <code>{parameter.name}</code>
                                    {parameter.type && (
                                      <span className="muted">
                                        {parameter.type}
                                      </span>
                                    )}
                                  </li>
                                ))}
                              </ul>
                            ) : (
                              <p className="muted small">
                                {t("noNodeParameters")}
                              </p>
                            )}
                          </section>
                        </div>
                      </>
                    ) : (
                      <p className="library-status muted">
                        {t("librarySelectNode")}
                      </p>
                    )}
                  </section>
                </div>
              </>
            )}
          </>
        )}
        {error && (
          <div className="notice error library-error" role="alert">
            {error}
          </div>
        )}
      </div>
      <footer>
        {totalImported > 0 && (
          <span className="library-session-status" role="status">
            <Check size={14} aria-hidden="true" />
            {countLabel(
              t,
              totalImported,
              "libraryImportedOne",
              "libraryImportedCount",
            )}
          </span>
        )}
        <button type="button" className="button secondary" onClick={onClose}>
          {t("close")}
        </button>
        {selectedProject && (
          <button
            type="button"
            className="button primary"
            disabled={!selectedItem || pending}
            onClick={() => selectedItem && void handleImport(selectedItem)}
          >
            {pending && (
              <Loader2 size={14} className="spin" aria-hidden="true" />
            )}
            {pending
              ? t("importingDefinition")
              : selectedImportedCount > 0
                ? t("importAnotherCopy")
                : t("import")}
          </button>
        )}
      </footer>
    </Modal>
  );
}

export default function LibraryDialog({
  snapshot,
  onClose,
}: {
  snapshot: Snapshot;
  onClose: () => void;
}) {
  const { id, commit } = useWorktree();
  const library = useApiResource<LibraryItem[]>("/library");
  return (
    <LibraryBrowser
      currentProject={snapshot.worktree.project}
      pythonEnabled={!!snapshot.python_enabled}
      items={library.data || []}
      loading={library.pending}
      loadError={library.error}
      onReload={library.reload}
      onImport={async (item) => {
        await commit((base) =>
          api<Snapshot>(
            `/worktrees/${id}/import`,
            send({
              revision: base.revision,
              source_worktree: item.worktree,
              kind: item.kind,
              id: item.id,
            }),
          ),
        );
      }}
      onClose={onClose}
    />
  );
}
