# [Bug] Image files are accepted but the default fast parsing strategy fails only during processing

> Local draft only. Not submitted. Search existing open and closed issues before filing.

## Nexent Version

v2.8.5

## Problem Description

JPG and PNG files can be uploaded successfully, but processing with the default path later fails with `PROCESS_FAILED`, zero chunks, and `The fast strategy is not available for image files.` In the observed path, the parser uses `fast` without selecting a strategy supported by image input.

This delays a deterministic compatibility error until after upload and gives users no successful image-to-knowledge-base route from the default configuration.

## Reproduction Steps

1. Upload a `.jpg` or `.png` file through `/file/upload`.
2. Request processing through `/file/process` using `chunking_strategy=basic` and poll the knowledge-base file status.
3. Observe `PROCESS_FAILED`, zero chunks, and the fast-strategy error.

## Expected Behavior

Before processing starts, Nexent should select an image-compatible parser/strategy or return a clear preflight validation message that states the required parser and dependency.

## Actual Behavior

Upload succeeds; the task later fails after attempting the unsupported `fast` strategy.

## Additional Information

Observed twice in a local v2.8.5 integration, with saved raw task receipts. Likely areas to inspect are the unstructured processor strategy default and the parser runtime call path. This report does not claim that configuring a vision model alone should make this parsing route work.
