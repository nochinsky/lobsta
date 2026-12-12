// Package version holds lobsta's version, set at release time with
//
//	go build -ldflags "-X github.com/nochinsky/lobsta/internal/version.Version=0.7.0"
package version

// Version is lobsta's version (without the leading v).
var Version = "0.7.0"

// UserAgent is sent with every HTTP request lobsta makes.
func UserAgent() string { return "lobsta/" + Version }
