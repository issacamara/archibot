import "@testing-library/jest-dom/vitest";

// jsdom has no modal <dialog>. Emulate showModal/close, and make focus() outside an open modal a
// no-op like the real inert page, so tests fail if code focuses the page while a modal is open.
const open = new Set<HTMLDialogElement>();
const focus = HTMLElement.prototype.focus;
HTMLElement.prototype.focus = function (...a) {
  const modals = [...open].filter((d) => d.isConnected); // an unmounted modal releases the page
  if (modals.length && !modals.some((d) => d.contains(this))) return;
  focus.apply(this, a);
};
HTMLDialogElement.prototype.showModal = function () {
  this.setAttribute("open", "");
  open.add(this);
};
HTMLDialogElement.prototype.close = function () {
  open.delete(this);
  this.removeAttribute("open");
  this.dispatchEvent(new Event("close"));
};
