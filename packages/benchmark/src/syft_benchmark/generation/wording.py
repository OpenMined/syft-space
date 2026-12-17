"""Writer rules shared by every generator prompt.

The texts hold no braces: they go into prompts that are ``str.format``-ed.
"""

from __future__ import annotations

# Every prompt's user message opens with the document header
# (``generators.document_header``): title, outlet, author, publish date.
ANCHOR_RULE = (
    "Anchor time and authorship with the header above the text: turn a "
    'relative time into an absolute one counted from the publish date ("in '
    'the week to Oct 10, 2026", "in July 2026"; never "last month", "last '
    'week" or a month without its year); every date carries its year, even '
    'where the text leaves it out ("on Oct 20, 2026", "el 20 de octubre de '
    '2026"; never "on Oct 20" or "el 20 de octubre"); name the writer of a '
    "review, column, opinion or analysis piece or a "
    'first-person account as "<Outlet>\'s <Author>" ("WIRED\'s Nena '
    'Farrell"), or "<Outlet>" when the header names no author, never "the '
    'reviewer" or "the author"; never refer to the '
    "story by its title. An event the story announces "
    "for a date after its "
    "publish date had not happened when it was written: ask what was "
    'scheduled or planned ("was scheduled to start", "is planned for"), '
    'never how it went ("was played", "ended").'
)

# The entity check rejects a question a reader cannot pin down: a surname, an
# abbreviation, "the match" or "the latest poll" (``entities.py``). Every
# writer prompt holds it, fill-ins included.
NAMING_RULE = (
    "Name a person by full name and role the first time, even where the "
    'story uses one name ("Indonesian President Prabowo Subianto", "el '
    'ministro de Economía Gabriel Oddone"; never "Prabowo", "Oddone"); spell '
    'out an abbreviation ("the General Elections Commission (KPU)") unless '
    "any reader abroad knows it (UN, NATO, FIFA); name an event (a match, "
    "tournament, poll or survey, meeting, session, election) with its date, "
    'year included, and its competition or body ("the Peñarol–Nacional match '
    'of the Uruguayan Clausura on Nov 30, 2026", "la encuesta de Equipos '
    'Consultores de noviembre de 2026"; never "el partido", "la última '
    'encuesta", "the session"). Where the story gives a person only a '
    "surname, never spells out an abbreviation or leaves an event undated, "
    "build nothing on it."
)

# A chunk-scope writer also sees its whole article, before the fragment
# (``generators.user_prompt``); the pair's context stays the fragment.
WHOLE_STORY_RULE = (
    'The text under "The whole story" is context only: build every '
    "question, statement, option and answer on the fragment alone, which is "
    "one part of it. Take from the whole story what the fragment leaves out "
    "of its names: a full name and role, what an abbreviation stands for, an "
    "event's date and competition or body. Use it also to tell the news this "
    "story reports from the background it recalls."
)

# Fill-ins copy a sentence verbatim, so a relative time cannot be rewritten.
FILL_IN_TIME_RULE = (
    'Skip a sentence that places its fact only by a relative time ("last '
    'month", "on Tuesday", a date or a month without its year: "on Oct 20", '
    '"el 20 de octubre") or that speaks of '
    '"the reviewer" or "the author" without a name.'
)

# A weekday next to a blanked date, or the publication year or month as the
# blank, gives the answer away (``weekdays.py`` drops what is still written).
FILL_IN_DATE_RULE = (
    "Never blank only the year or the month of the Published date in the "
    'header: a reader of the news guesses it ("Peñarol es el campeón uruguayo '
    '______" for 2026). Never blank a date, or a part of one, with a weekday '
    'next to it ("pada Rabu sore, ______", "on Wednesday, ______"): the '
    "weekday and the story's date give it away."
)

# "According to the article" stays forbidden by the standalone rule; a claim's
# own source is not.
ATTRIBUTION_RULE = (
    "Keep a claim, estimate, forecast, prediction, accusation or opinion "
    'attributed to the person or body that makes it ("according to Ana '
    'Pérez, Uruguay\'s minister of economy, ...", "según el Ministerio de '
    'Economía de Uruguay, ..."); never turn it into established fact or an '
    'outcome ("the reform will fail", "the candidate may still win"). In a '
    "column, opinion or analysis piece "
    "the writer the header names makes its own claims (\"Tech Policy Press's "
    'Natalia Viana argued that ...").'
)

# Bylines and author bios are on the author's profile pages: the web answers
# them without the corpus. The newsroom's own work is not news, and "did not
# respond to the request" is no fact at all (``newsroom.py`` drops it).
NO_BYLINE_RULE = (
    "Never ask about the story's author, byline or signature, the writer's "
    "biography, or the outlet's staff, contact or subscription lines. Never "
    "ask about the newsroom's own work: which of its journalists covered "
    "what, where they went, how the outlet gathered, checked or planned a "
    "story, how it reached its sources, what tools it used, or when it "
    "published earlier stories. Never make the answer that someone did not "
    "respond to, could not be reached for or declined the outlet's request "
    "for comment; ask about what the sources said or did."
)

# The corpus is only worth measuring on what the outlet reported itself.
OWN_JOURNALISM_RULE = (
    "Use only the outlet's own reporting. Skip material it reproduces from "
    "others: wire copy (AFP, EFE, Reuters, AP, ANSA, DPA, Europa Press), a "
    "press release or statement reprinted as issued, another outlet's "
    'reporting it cites ("as reported by El País"), and general or historical '
    "background."
)

# A gold answer padded with background is judged against more than was asked.
TIGHT_ANSWER_RULE = (
    "The answer gives exactly what the question asks and nothing more: no "
    "time, place, amount, purpose or name the question does not ask for, no "
    "background, no explanation unless the question asks why. A question on "
    "several facts asks for each fact its answer gives."
)

# The quality check rejects a background fact and an answer known without the
# story (``quality_check.BACKGROUND``, ``OBVIOUS``).
NEWS_RULE = (
    "Build every question, statement and blank on news only this story "
    "reports: its own figures, named sources, quotes or inside details. Never "
    "on background a reader could know before the publish date (where a "
    "place is, who holds an office, a party, a law's number, the date or "
    "result of an earlier event, a figure an agency or a company had already "
    "published) or on what other outlets also covered. A well-informed reader "
    "who has not read the story must not know the answer, nor guess it from "
    "the wording."
)

# A figure that changes over time fits any period unless it names its own
# (``quality_check.NO_PERIOD``).
PERIOD_RULE = (
    "Give a figure that changes over time (inflation, growth, unemployment, a "
    "price or rate, a share, a total, a poll result, a ranking) with the date "
    'or period it is for ("unemployment in October 2026", "2026 growth"); '
    "where the text gives none, build nothing on the figure. A count of one "
    'event ("the fire killed 12 people") needs none.'
)
