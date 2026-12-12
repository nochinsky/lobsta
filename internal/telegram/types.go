package telegram

// The parts of the Bot API's objects that lobsta reads.

type Update struct {
	UpdateID                 int64          `json:"update_id"`
	Message                  *Message       `json:"message"`
	CallbackQuery            *CallbackQuery `json:"callback_query"`
	StoppedMessageGeneration *Stopped       `json:"stopped_message_generation"`
}

type Message struct {
	MessageID int64       `json:"message_id"`
	From      *User       `json:"from"`
	Chat      *Chat       `json:"chat"`
	Text      string      `json:"text"`
	Caption   string      `json:"caption"`
	Photo     []PhotoSize `json:"photo"`
	Document  *File       `json:"document"`
	Audio     *File       `json:"audio"`
	Video     *File       `json:"video"`
	Voice     *File       `json:"voice"`
}

type User struct {
	ID        int64  `json:"id"`
	FirstName string `json:"first_name"`
	Username  string `json:"username"`
}

type Chat struct {
	ID   int64  `json:"id"`
	Type string `json:"type"`
}

type PhotoSize struct {
	FileID string `json:"file_id"`
}

type File struct {
	FileID   string `json:"file_id"`
	FileName string `json:"file_name"`
	MimeType string `json:"mime_type"`
}

type CallbackQuery struct {
	ID      string   `json:"id"`
	Data    string   `json:"data"`
	From    *User    `json:"from"`
	Message *Message `json:"message"`
}

// Stopped: the user tapped Stop under a streaming draft.
type Stopped struct {
	Chat    *Chat `json:"chat"`
	DraftID int64 `json:"draft_id"`
}

// Button is one inline keyboard button.
type Button struct {
	Text         string `json:"text"`
	CallbackData string `json:"callback_data"`
}
