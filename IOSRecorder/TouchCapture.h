#import <Foundation/Foundation.h>

/// Swizzles UIApplication sendEvent: to capture UIKit touches in the current
/// process. Safe to call multiple times; installs once per process.
void IORecorderTouchCaptureInstall(void);
