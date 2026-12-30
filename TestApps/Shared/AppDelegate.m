#import "AppDelegate.h"
#import "RootViewController.h"

@implementation IORecorderTestAppDelegate

- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)launchOptions {
    self.window = [[UIWindow alloc] initWithFrame:[UIScreen mainScreen].bounds];
    self.window.backgroundColor = [UIColor blackColor];
    self.window.rootViewController = [[IORecorderTestRootViewController alloc] init];
    [self.window makeKeyAndVisible];
    return YES;
}

@end
