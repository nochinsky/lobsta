// lobsta: a small self-hosted Telegram assistant for any OpenAI-compatible model.
package main

import (
	"os"

	"github.com/nochinsky/lobsta/internal/cli"
)

func main() {
	os.Exit(cli.Main(os.Args[1:]))
}
