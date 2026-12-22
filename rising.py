"""How fast is a story being picked up? Reach says how big a story is; this says whether it is taking off now.

    rising(items)   how many outlets joined the story in the last WINDOW_H hours, if that makes it a rising one, else 0

An outlet joins when it first publishes on the story, so its tenth update doesn't count again. A story rises when at
least JOINED outlets joined in the window, telling the same event, and more than joined in the window before. It is
worked out from the times in the outlets' own feeds: no model, and nothing to remember between runs.
"""
WINDOW_H = 3
JOINED = 3
ALIKE = 0.25  # headlines sharing this much (build.alike) tell the same event


def rising(items):
    from build import alike, outlet
    first = {}
    for i in items:
        k = outlet(i["credit"])
        if k not in first or i["age"] > first[k]["age"]:
            first[k] = i
    new = [i for i in first.values() if i["age"] <= WINDOW_H]
    before = sum(WINDOW_H < i["age"] <= 2 * WINDOW_H for i in first.values())
    # Grouping sometimes lumps several events on one subject together. Outlets joining different ones are not a rise.
    same = max((sum(alike(a["title"], b["title"]) >= ALIKE for b in new) for a in new), default=0)
    return same if same >= JOINED and same > before else 0
