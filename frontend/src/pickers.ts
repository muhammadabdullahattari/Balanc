/** Date and time fields open their picker from a click anywhere in the field,
 * not only on the small calendar icon. Typing a date still works as before. */
const PICKER_TYPES = new Set([
  "date",
  "month",
  "week",
  "time",
  "datetime-local",
]);

export function openPickersOnClick(root: Document = document) {
  root.addEventListener("click", (event) => {
    const field = event.target;
    if (
      !(field instanceof HTMLInputElement) ||
      !PICKER_TYPES.has(field.type) ||
      field.disabled ||
      field.readOnly ||
      typeof field.showPicker !== "function"
    )
      return;
    try {
      field.showPicker();
    } catch {
      // Some browsers refuse outside a direct gesture; the icon still works.
    }
  });
}
