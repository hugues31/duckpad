// Mark the edges of scrollable lists that hide more items, so styles can fade
// them: data-more-above once scrolled, data-more-below until the end.
for (const list of document.querySelectorAll<HTMLElement>(
  "[data-scroll-fade]",
)) {
  const mark = () => {
    list.toggleAttribute("data-more-above", list.scrollTop > 1);
    list.toggleAttribute(
      "data-more-below",
      list.scrollTop + list.clientHeight < list.scrollHeight - 1,
    );
  };
  list.addEventListener("scroll", mark, { passive: true });
  new ResizeObserver(mark).observe(list);
}

export {};
