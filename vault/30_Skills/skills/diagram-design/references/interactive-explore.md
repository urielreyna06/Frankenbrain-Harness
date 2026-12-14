# Interactive Exploration Document

Applies to **Architecture** or **Data flow** diagrams when the user requests an "interactive topology" or "explore connections" view.

## Rules

1. Start with [the exploration template](../assets/template-explore.html). It is a complete single-file example. Keep its controller verbatim.
2. Preserve the template's light/dark theme switch and readable print palette when applying a project skin.
3. Size each node for its longest rendered label plus icon and side padding. Use its rounded shape for keyboard focus and check narrow screens with the longest real names.
4. Map role icons to component functions and match each filter's color and line pattern to its connectors.
5. Group runtime boundaries only when the source supports them.
6. Use one `data-explore-root` containing one graph.
7. Give each service group a unique `data-node` key; wrap each arrow and its label in one group with `data-from`, `data-to`, and `data-kind`. The endpoints must match node keys and every kind must have a labeled filter.
8. Copy the template's filter, status, reset, and service-detail markup and adapt their labels to the reader's language.
9. Keep details visible in the document and use only relationships established by the source.
10. When generating from a project folder, derive nodes and links from the supplied code and documentation and omit secrets and environment files.

## Verification

- Check hover, keyboard focus, pinning, following a neighbor, clearing the selection, and filtering.
- With JavaScript disabled or in print, verify that the complete graph and details remain readable.
