// Package data holds the files lobsta ships inside its binary: the sandbox's Containerfile,
// the eval cases and the documented example configuration.
package data

import _ "embed"

//go:embed Containerfile
var Containerfile []byte

//go:embed evals.toml
var Evals string

//go:embed config.example.toml
var ConfigExample string
