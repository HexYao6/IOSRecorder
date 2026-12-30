#import <Foundation/Foundation.h>

/// Starts the Unix Domain Socket aggregation server (SpringBoard process only).
void IORecorderIPCStartServer(void);

/// Sends one action from an injected app to the aggregation server.
BOOL IORecorderIPCSendAction(NSDictionary *action);

/// Sends an action asynchronously on a serial background queue.
void IORecorderIPCDispatchAction(NSDictionary *action);

/// Touch activity heartbeat (state: begin/ping/end) for idle-timeout tracking.
void IORecorderIPCDispatchActivity(NSString *touchID, NSString *state);
