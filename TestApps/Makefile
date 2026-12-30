ARCHS = arm64
TARGET = iphone:clang:15.6:15.0
THEOS_PACKAGE_SCHEME = rootless

include $(THEOS)/makefiles/common.mk

APPLICATION_NAME = RecorderTestA RecorderTestB

# Sign test apps with ldid + entitlements so they run like other rootless
# jailbreak applications (unsandboxed) and can reach the tweak's IPC socket.
TARGET_CODESIGN = ldid

RecorderTestA_FILES = Shared/main.m Shared/AppDelegate.m Shared/RootViewController.m
RecorderTestA_FRAMEWORKS = UIKit Foundation QuartzCore
RecorderTestA_CFLAGS = -fobjc-arc -I$(THEOS_PROJECT_DIR)/Shared
RecorderTestA_RESOURCE_DIRS = AppA/Resources
RecorderTestA_CODESIGN_FLAGS = -S$(THEOS_PROJECT_DIR)/entitlements.plist

RecorderTestB_FILES = Shared/main.m Shared/AppDelegate.m Shared/RootViewController.m
RecorderTestB_FRAMEWORKS = UIKit Foundation QuartzCore
RecorderTestB_CFLAGS = -fobjc-arc -I$(THEOS_PROJECT_DIR)/Shared
RecorderTestB_RESOURCE_DIRS = AppB/Resources
RecorderTestB_CODESIGN_FLAGS = -S$(THEOS_PROJECT_DIR)/entitlements.plist

include $(THEOS_MAKE_PATH)/application.mk
