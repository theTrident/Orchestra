"""Deterministic, offline, fictional scenario for trying the public workflow."""
import re
import uuid

GOAL = ("Choose a venue for a fictional paper-plane exhibition. Teal Hall costs 80 yuan and seats 100. "
        "Orange Hall costs 110 yuan and seats 140. Ask me whether budget or capacity matters more.")


def action(kind, message, jobs=(), options=(), recommendation=""):
    return dict(action=kind, message=message, jobs=list(jobs), options=list(options), recommendation=recommendation)


def job(worker, instruction, *inputs):
    return dict(worker=worker, instruction=instruction, inputs=list(inputs))


def result(summary, *evidence, outcome="done"):
    return dict(outcome=outcome, summary=summary, evidence=list(evidence))


def seating_goal(text):
    if re.fullmatch(r"[1-9][0-9]{0,5}", text):
        noun = "guest" if text == "1" else "guests"
        return f"Check both venues for {text} {noun}."
    return None


def seating_guests(goal):
    match = re.fullmatch(r"Check both venues for ([1-9][0-9]{0,5}) guests?\.", goal)
    return int(match[1]) if match else None


def compare_venues(checks, delivered, analyst, instruction):
    # A saved two-worker team can reuse a quote worker as its analyst in the next batch.
    if all(check["worker"] != analyst for check in checks):
        inputs = [t["id"] for t in delivered] if delivered else ["@" + check["worker"] for check in checks]
        checks.append(job(analyst, instruction, *inputs))
    return action("delegate", "Check both venues and compare their results.", checks)


def seating_turn(role, context, guests):
    audience = f"{guests} guest" if guests == 1 else f"{guests} guests"
    if role == "lead":
        tasks = context["tasks"]
        current = [t for t in tasks if t.get("assignment") == len(context["goals"])]
        if not current or len(current) == 2:
            checks = [] if current else [job(t["worker"], f"Check the saved quote for {audience}", t["id"])
                                         for t in tasks[:2]]
            return compare_venues(checks, current, tasks[2]["worker"], "Summarize both seating options")
        return action("finish", current[-1]["result"]["summary"])
    inputs = context["inputs"]
    if len(inputs) == 2:
        checks = [item["result"]["summary"] for item in inputs]
        return result(f"For {audience}: " + " ".join(checks), *checks)
    quote, = inputs
    venue, seats = {"T1": ("Teal", 100), "T2": ("Orange", 140)}[quote["id"]]
    balance = seats - guests
    noun = "seat" if abs(balance) == 1 else "seats"
    capacity = f"has {balance} spare {noun}" if balance >= 0 else f"is short by {-balance} {noun}"
    return result(f"{venue} Hall {capacity}.", quote["result"]["summary"], f"{seats} - {guests} = {balance}")


def venue_choice(context):
    decisions = context["decisions"]
    if decisions:
        decision = decisions[-1]
        reply = decision["answer"].strip().casefold()
        # Older snapshots keep their original option labels. Their order identifies the venues.
        options = [option.casefold() for option in decision.get("options", [])]
        if reply in options[:2]:
            return ("Teal", "Orange")[options.index(reply)]
    else:
        reply = " ".join(context["preferences"]).casefold()
    budget = any(term in reply for term in ("budget", "teal", "cheaper", "lower cost"))
    capacity = any(term in reply for term in ("capacity", "orange", "seats"))
    if budget == capacity:
        return None
    return "Teal" if budget else "Orange"


class Demo:
    def cancel(self):
        pass

    def turn(self, role, thread, context, notify):
        notify("thread", thread or ("demo-" + uuid.uuid4().hex[:10]))
        if "live_review" in context:
            return action("adjust", "The exhibition team has recorded your note.")
        if len(context["goals"]) > 1:
            guests = seating_guests(context["goals"][-1])
            if guests:
                return seating_turn(role, context, guests)
        if role != "lead":
            return self.worker(context)
        tasks = context["tasks"]
        if not tasks or len(tasks) == 2:
            checks = [] if tasks else [job("Teal", "Verify the price and seats at Teal Hall"),
                                       job("Orange", "Verify the price and seats at Orange Hall")]
            analyst = (tasks or checks)[0]["worker"] if context.get("team_size") == 2 else "analysis"
            return compare_venues(checks, tasks, analyst, "Compare cost and capacity")
        if len(tasks) == 3:
            venue = venue_choice(context)
            if venue is None:
                return action("ask", "Teal Hall saves 30 yuan. Orange Hall has 40 more seats. Which matters more?",
                              options=["Budget first", "Capacity first"],
                              recommendation="Choose Teal Hall for up to 100 guests, or Orange Hall for a larger group.")
            analysis = tasks[2]
            return action("delegate", "Return the decision to the original analyst.",
                          [job(analysis["worker"], f"Confirm the selection of {venue} Hall", analysis["id"])])
        return action("finish", tasks[-1]["result"]["summary"])

    @staticmethod
    def worker(context):
        # The demo has two fixed source tasks. Their IDs survive changes to display names.
        if context["task_id"] == "T1":
            return result("Teal Hall costs 80 yuan and seats 100.", "Quote A: 80 yuan for 100 seats")
        if context["task_id"] == "T2":
            return result("Orange Hall costs 110 yuan and seats 140.", "Quote B: 110 yuan for 140 seats")
        if len(context["inputs"]) == 2:
            return result("Teal Hall saves 30 yuan. Orange Hall offers 40 more seats. A priority is needed.",
                          "110 - 80 = 30", "140 - 100 = 40", outcome="needs_input")
        venue = venue_choice(context)
        if venue is None:
            return result("Please confirm whether budget or capacity matters more.", outcome="needs_input")
        facts = "80 yuan for 100 seats" if venue == "Teal" else "110 yuan for 140 seats"
        basis = context["decisions"][-1]["answer"] if context["decisions"] else " ".join(context["preferences"])
        return result(f"Selected {venue} Hall at {facts}.", basis)
