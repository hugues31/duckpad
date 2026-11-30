// Highlight the section being read in every table of contents of a guide.
const links = [
  ...document.querySelectorAll<HTMLAnchorElement>("[data-toc] a[href^='#']"),
];
const labels = document.querySelectorAll<HTMLElement>("[data-toc-current]");
const mobile = document.querySelector<HTMLDetailsElement>(".mobile-toc");

const idOf = (link: HTMLAnchorElement) => {
  try {
    return decodeURIComponent(link.hash.slice(1));
  } catch {
    return "";
  }
};
const targets = [...new Set(links.map(idOf))]
  .map((id) => document.getElementById(id))
  .filter((target): target is HTMLElement => target !== null)
  .sort((a, b) =>
    a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1,
  );

let active: HTMLElement | undefined;
// A section chosen in the outline, with the scroll position its link jumps to
// and how far the page still is from it.
let pinned: { target: HTMLElement; top: number; distance: number } | undefined;
let frame = 0;

const root = document.documentElement;
const scrollOffset = () =>
  parseFloat(getComputedStyle(root).scrollPaddingTop) || 0;

function locate() {
  if (pinned) return pinned.target;
  const offset = scrollOffset();
  const threshold = offset + Math.min(120, innerHeight * 0.2);
  let found = targets[0];
  for (const target of targets) {
    if (target.getBoundingClientRect().top > threshold) break;
    found = target;
  }
  // Short final sections never reach the top: at the end of the page, follow
  // the last heading the reader can see.
  if (scrollY > 0 && innerHeight + scrollY >= root.scrollHeight - 2) {
    for (const target of targets)
      if (target.getBoundingClientRect().top < innerHeight) found = target;
  }
  return found;
}

function keepInView(link: HTMLAnchorElement) {
  const list = link.closest<HTMLElement>("[data-toc]");
  if (!list || list.scrollHeight <= list.clientHeight) return;
  // Measure from the list itself: links may sit in positioned groups, and
  // pinned labels or edge fades may cover the scroll padding.
  const top =
    link.getBoundingClientRect().top -
    list.getBoundingClientRect().top +
    list.scrollTop;
  const style = getComputedStyle(list);
  const above = parseFloat(style.scrollPaddingTop) || 0;
  const below = parseFloat(style.scrollPaddingBottom) || 0;
  if (
    top < list.scrollTop + above ||
    top + link.offsetHeight > list.scrollTop + list.clientHeight - below
  )
    list.scrollTop = top - list.clientHeight / 3;
}

function update() {
  frame = 0;
  const next = locate();
  if (next === active) return;
  active = next;
  let text = "";
  for (const link of links) {
    if (next && idOf(link) === next.id) {
      link.setAttribute("aria-current", "true");
      text ||= link.dataset.label || link.textContent?.trim() || "";
      keepInView(link);
    } else link.removeAttribute("aria-current");
  }
  labels.forEach((label) => (label.textContent = text));
}

const schedule = () => {
  frame ||= requestAnimationFrame(update);
};

if (targets.length) {
  for (const link of links)
    link.addEventListener("click", () => {
      // Keep the chosen section highlighted even if it cannot scroll to the
      // top, until the page moves away from where the link takes it.
      const target = document.getElementById(idOf(link));
      if (mobile) mobile.open = false;
      if (!target) return;
      const top = Math.max(
        0,
        Math.min(
          root.scrollHeight - innerHeight,
          target.getBoundingClientRect().top + scrollY - scrollOffset(),
        ),
      );
      pinned = { target, top, distance: Math.abs(scrollY - top) };
      schedule();
    });
  addEventListener(
    "scroll",
    () => {
      // The smooth jump only brings the page closer; any other scroll, from a
      // wheel, a key or the scrollbar, releases the chosen section.
      if (pinned) {
        const distance = Math.abs(scrollY - pinned.top);
        if (distance > pinned.distance + 1) pinned = undefined;
        else pinned.distance = distance;
      }
      schedule();
    },
    { passive: true },
  );
  addEventListener("resize", schedule);
  update();
}

if (mobile) {
  mobile.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && mobile.open) {
      mobile.open = false;
      mobile.querySelector("summary")?.focus();
    }
  });
  document.addEventListener("click", (event) => {
    if (mobile.open && !mobile.contains(event.target as Node))
      mobile.open = false;
  });
}
