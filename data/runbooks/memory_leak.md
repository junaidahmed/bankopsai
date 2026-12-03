# Memory leak in a service

## Symptoms
Memory grows steadily, long GC pauses, OutOfMemoryException. Typically seen in StatementService.

## Recommended actions
Take memory dumps and compare heaps; dispose streams and caches correctly.
