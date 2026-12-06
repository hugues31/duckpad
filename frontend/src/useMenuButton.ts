import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { moveMenuFocus } from "./ActionMenu";

const ITEMS = '[role^="menuitem"]';

/**
 * A menu that a button opens below itself: focus moves into it, the arrow keys
 * move between its items, and Escape, Tab or a click outside closes it.
 */
export function useMenuButton() {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const close = () => {
    setOpen(false);
    trigger.current?.focus();
  };
  useEffect(() => {
    if (!open) return;
    menu.current?.querySelector<HTMLElement>(ITEMS)?.focus();
    const outside = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  return {
    open,
    close,
    root,
    trigger: {
      ref: trigger,
      "aria-haspopup": "menu" as const,
      "aria-expanded": open,
      onClick: () => setOpen(!open),
      onKeyDown: (event: KeyboardEvent) => {
        if (event.key === "ArrowDown") {
          event.preventDefault();
          setOpen(true);
        }
      },
    },
    menu: {
      ref: menu,
      role: "menu",
      onKeyDown: (event: KeyboardEvent) => {
        if (event.key === "Escape") {
          event.preventDefault();
          close();
        }
        if (event.key === "Tab") close();
        moveMenuFocus(event, [
          ...menu.current!.querySelectorAll<HTMLElement>(ITEMS),
        ]);
      },
    },
  };
}
