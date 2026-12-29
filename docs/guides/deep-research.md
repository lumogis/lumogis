# Deep research

Switch it on for one question, and Lumogis searches the web several times, reads the pages and writes a report with its sources. It takes minutes, not seconds.

The model on your home computer writes the report. **It can be wrong**, so open the pages for anything that matters.

## Ask

1. In a chat, press **+** and switch on **Deep research**.
2. Write one question and send it.

Lumogis answers at once that it is researching. A line under the answer shows what it is doing, with **Stop**. You can leave the page: the report replaces that answer when it is ready.

The switch is for the next question only. A follow-up is an ordinary question again: like all of a chat's text, the report then goes to the model that answers it, which is an online one if you or Auto pick one. **Regenerate**, **Retry** and editing a research question research it again.

## What you get

- A short answer, then a few sections.
- A number after each sentence that leads to the page it came from.
- The pages as links at the end.
- The parts of your question it found nothing for, named.

The headings are in English or German. Reports are plain and shorter than those of large online services, and often answer only a part of a question.

## What leaves your home

- Search words that the model on your computer wrote from your question go to Brave and Mojeek, through the search service on your computer, and to Wikipedia.
- The pages it opens see this home's internet address.

Your documents, notes, mail, memory and earlier chats are never sent, and nothing about you beyond what you typed in the question. Lumogis does not ask a site's `robots.txt`: it fetches a few pages because you asked for them now.

A fixed check keeps back search words that look like an e-mail address, a run of six or more digits (years such as 2026 aren't counted), an IBAN or a link with a password. It does not catch names or street addresses, so leave those out of the question.

## What it needs

- **Web search** switched on by an admin: [Turn on web search](../deployment/quickstart.md#turn-on-web-search).
- A privacy level above **Local only**.
- **Gemma 4 12B** as the model on your computer. Without it the switch is not shown.
- A saved chat, and no file with the question.

How long it takes depends on the computer. In a test on four processor cores without a graphics card, one question took 20 to 25 minutes. A graphics card makes it much faster.

## One at a time

Lumogis researches one question at a time for the whole household; the next one waits. Each member can have one unfinished research. While it runs, other answers and the speakers may have to wait for a step to end.

## When there is no report

The answer says why: nothing usable was found, the search engines did not answer, web search was switched off, or the model did not answer. A restart of Lumogis ends a research; ask again.

## What can go wrong

- A page can say something false. Lumogis checks that each quoted sentence is on the page and that the numbers match, not that the page is right.
- A sentence can say more than its pages do. In our last test about one in ten did.
- It can leave out something important that a page says. For health, money or the law, read the pages and ask somebody who knows.
- A paragraph on a page that speaks to an assistant or to "AI" is left out, as far as fixed word rules notice it. They can't catch everything.
- It does no sums. Ask how much 1.4 percent of an amount is as an ordinary question.
