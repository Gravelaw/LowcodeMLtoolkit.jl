# Limits

What Ithax-ML can't do, or shouldn't be used for.

## Size

- Data must fit in memory. The app is designed for up to 10 million rows with 50 columns.
- A target is a number, or a label with 2 to 100 classes.

## People

- One person uses a project at a time.
- There are no user accounts. The workbench answers only on your own computer. Don't put it on a network for others.

## Dates with a time zone

- In the night when the clocks go back, one hour comes twice. When test rows are set aside by time, that whole hour stays in one part.
- The note on how many rows of a combined table get values dated later than the row compares what the clocks showed. In that night the number can be a few rows off.

## Personal data and AI assistants

- What an AI assistant receives goes to the company that runs it. Rows are included only if you allow them.
- With **Results only**, it gets no names and no rows, once you ticked the columns that identify people. [Some limits stay](assistants.md#what-stays-possible).

## Systems

- Tested on Windows and Linux. New on Macs, with less use there.
- Windows on ARM is not supported yet.

## What no tool can check for you

- What your own Python function did to the column you predict. If it replaced that column, test rows are not found in a file that holds only the columns the function read.
- Whether rows were added twice under two new numbers, while the second number is an input. Then the rows differ for the model, and nothing is said.
- Whether the rows you learned from resemble the rows you will predict.
- Whether the rule for a category without training rows is right. It is a guess from its neighbours or from the person who chose it.
- Whether a column was really known at the time. The app asks, and believes your answer.
- Whether a pattern is a cause. Models and tests show what goes together.
