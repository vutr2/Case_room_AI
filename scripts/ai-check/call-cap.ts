/**
 * A hard cap on the number of model calls of a script (route-eval, red-team). It is the only
 * spending cap for models without a price (NVIDIA's catalog): the meter of ./meter.ts cannot
 * reserve a cost it does not know.
 */
import type { GatewayLayer, Next, StructuredRequest, StructuredResponse } from "@ccr/ai";

/** The cap was reached: the script must stop, not skip the call and continue. */
export class CallCapReached extends Error {
  override name = "CallCapReached";
}

/** A counter shared by every client of one run, so the cap holds across tiers and attacks. */
export interface CallCounter {
  calls: number;
  maxCalls: number;
}

/** Gateway layer that stops the run before the call that would pass the shared cap. */
export class CallCapLayer implements GatewayLayer {
  readonly name = "call-cap";

  /** `counter` is shared: several gateways built for one run count against the same cap. */
  constructor(private readonly counter: CallCounter) {}

  /** Count the call, or throw CallCapReached when the cap is reached. */
  handle<T>(request: StructuredRequest<T>, next: Next): Promise<StructuredResponse<T>> {
    if (this.counter.calls >= this.counter.maxCalls) {
      return Promise.reject(new CallCapReached(`Call cap reached (${this.counter.maxCalls}); raise --max-calls to continue`));
    }
    this.counter.calls += 1;
    return next(request);
  }
}
