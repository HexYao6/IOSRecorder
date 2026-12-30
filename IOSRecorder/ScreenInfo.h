#import <Foundation/Foundation.h>

/// Screen geometry of the host process, read from UIScreen.mainScreen:
/// { points_width, points_height, pixels_width, pixels_height, scale }.
/// Returns an empty dictionary when no screen information is available.
/// Values are cached after the first successful read (portrait orientation,
/// which is what SpringBoard reports).
NSDictionary *IORecorderScreenInfo(void);
