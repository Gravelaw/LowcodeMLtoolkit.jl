# Limits

What Ithax-ML can't do, or shouldn't be used for.

## Size

- Data must fit in memory. The app is designed for up to 10 million rows with 50 columns.
- A target is a number, or a label with 2 to 100 classes.

## People

- One person uses a project at a time.
- There are no user accounts. The workbench answers only on your own computer. Don't put it on a network for others.

## Personal data and AI assistants

- What an AI assistant receives goes to the company that runs it. Rows are included only if you allow them.
- The setting that keeps single people out of its answers is still being tested. Don't connect an assistant to a project with personal data.

## Systems

- Tested on Windows and Linux. New on Macs, with less use there.
- Windows on ARM is not supported yet.

## What no tool can check for you

- Whether the rows you learned from resemble the rows you will predict.
- Whether a column was really known at the time. The app asks, and believes your answer.
- Whether a pattern is a cause. Models and tests show what goes together.
