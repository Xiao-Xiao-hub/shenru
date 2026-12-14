// 在固定版本 Ollama 源树内编译。只对标准输入里的消息运行部署渲染器。
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"

	"github.com/ollama/ollama/api"
	"github.com/ollama/ollama/model/renderers"
)

func main() {
	dec := json.NewDecoder(bufio.NewReader(os.Stdin))
	enc := json.NewEncoder(os.Stdout)
	for dec.More() {
		var req struct {
			Messages []api.Message
			Tools    []api.Tool
			Think    bool
		}
		if err := dec.Decode(&req); err != nil {
			panic(err)
		}
		prompt, err := renderers.RenderWithRenderer("qwen3.5", req.Messages, req.Tools, &api.ThinkValue{Value: req.Think})
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		if err := enc.Encode(prompt); err != nil {
			panic(err)
		}
	}
}
