#import <Foundation/Foundation.h>

/// Starts the persistent control channel server on 127.0.0.1:18082 (SpringBoard).
/// One console client holds the connection; its liveness is the recording lease.
void IORecorderControlStartServer(void);

/// YES when a control client is connected and its client_id matches (non-empty).
BOOL IORecorderControlIsClientAuthorized(NSString *clientID);

NSString *IORecorderControlCurrentClientID(void);

/// Pushes one lightweight JSON event line to the connected control client.
void IORecorderControlPushEvent(NSDictionary *event);
