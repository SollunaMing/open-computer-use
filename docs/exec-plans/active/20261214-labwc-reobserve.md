# U-K3-01: controlled labwc re-observation

The K3 acceptance plan requires long model decisions to use a new observation,
not a longer input lifetime. Scope: controlled Linux MCP only, with one
outstanding screenshot. Keep the default tool list and compositor unchanged.

- Test with synthetic requests first. Reject an unknown, replaced or consumed
  reference. Verify the original AT-SPI window, compositor instance, view ID
  and client rectangle before requesting pixels. Never re-resolve to a new
  target just because it has the same title.
- Recapture once without input. Require identical image and identity, discard
  stale AX indexes and issue only the new one-use ID. Changes or uncertainty
  require a new decision; never retry a potentially delivered action.
- Verify offline Go tests, race checks, vet and Linux/RISC-V build. Keep real
  desktop, deployed-client and model-latency acceptance as separate evidence.
- Pin the first capture to the trusted compositor PID, owner PID and exact
  view ID before pixels are read. Verify refusal for other windows, missing
  IDs and mismatched processes, including the valid zero-ID boundary. Keep
  implicit action read-back disabled and never fall back to an app query.
