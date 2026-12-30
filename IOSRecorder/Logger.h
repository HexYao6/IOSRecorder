#import <Foundation/Foundation.h>

extern NSString * const IORecorderVersionString;

NSString *IORecorderDataDirectory(void);
void IORecorderLog(NSString *format, ...) NS_FORMAT_FUNCTION(1, 2);

/// Appends one line to a file inside IORecorderDataDirectory using an atomic
/// O_APPEND write so multiple injected processes do not interleave output.
void IORecorderAppendLine(NSString *fileName, NSString *line);
