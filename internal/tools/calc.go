package tools

import (
	"errors"
	"fmt"
	"math"
	"math/big"
	"strconv"
	"strings"
	"unicode"
)

// calc: exact arithmetic without a sandbox. A small expression language with Python's
// semantics, since that's what models write: whole numbers of any size, / always divides
// exactly, // and % round toward minus infinity, ** binds tighter than a leading minus.
// Nothing here can run code.

// Calc is the calc tool.
func Calc() Tool {
	return Tool{
		Name: "calc",
		Description: "Evaluate an arithmetic expression exactly, e.g. '17.5 * 1.24 / 3' or 'sqrt(2) * log(10)'. " +
			"Supports + - * / // % **, parentheses and common math functions. Use it for any arithmetic.",
		Parameters: `{"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}`,
		Run: func(args map[string]any, _ *Turn) (string, error) {
			v, err := Evaluate(str(args, "expression"))
			if err != nil {
				return "", err
			}
			return v.repr()
		},
	}
}

const maxBits = 1 << 20 // no number larger than this (~315,000 digits): it would only eat memory

// value is a whole number (i), a float (f), or a list.
type value struct {
	i    *big.Int
	f    float64
	list []value
	seq  bool
}

func intValue(i *big.Int) value  { return value{i: i} }
func floatValue(f float64) value { return value{f: f} }

func (v value) isInt() bool { return v.i != nil }

func (v value) float() (float64, error) {
	if v.seq {
		return 0, errors.New("a list is not a number")
	}
	if !v.isInt() {
		return v.f, nil
	}
	f, _ := new(big.Float).SetInt(v.i).Float64()
	if math.IsInf(f, 0) {
		return 0, errors.New("int too large to convert to float")
	}
	return f, nil
}

func (v value) repr() (string, error) {
	switch {
	case v.seq:
		parts := make([]string, len(v.list))
		for i, item := range v.list {
			s, err := item.repr()
			if err != nil {
				return "", err
			}
			parts[i] = s
		}
		return "[" + strings.Join(parts, ", ") + "]", nil
	case v.isInt():
		s := v.i.String()
		if len(strings.TrimPrefix(s, "-")) > 4300 {
			return "", errors.New("the result has more than 4300 digits")
		}
		return s, nil
	}
	return formatFloat(v.f), nil
}

// formatFloat writes a float as Python's repr does: the shortest text that reads back as the
// same number, in plain notation from 1e-4 up to 1e16.
func formatFloat(f float64) string {
	switch {
	case math.IsInf(f, 1):
		return "inf"
	case math.IsInf(f, -1):
		return "-inf"
	case math.IsNaN(f):
		return "nan"
	}
	e := strconv.FormatFloat(f, 'e', -1, 64)
	exp, _ := strconv.Atoi(e[strings.IndexByte(e, 'e')+1:])
	if exp < -4 || exp >= 16 {
		return e
	}
	s := strconv.FormatFloat(f, 'f', -1, 64)
	if !strings.Contains(s, ".") {
		s += ".0"
	}
	return s
}

// Evaluate computes an expression.
func Evaluate(expression string) (value, error) {
	if len([]rune(expression)) > 2000 {
		return value{}, errors.New("expression too long")
	}
	p := &parser{}
	if err := p.lex(expression); err != nil {
		return value{}, err
	}
	v, err := p.expr()
	if err != nil {
		return value{}, err
	}
	if p.peek() != "" {
		return value{}, fmt.Errorf("not allowed: %q", p.peek())
	}
	return v, nil
}

type token struct {
	text string
	kind byte // 'n' number, 'a' name, 'o' operator
}

var operators = map[string]bool{"+": true, "-": true, "*": true, "/": true, "//": true, "%": true, "**": true,
	"(": true, ")": true, "[": true, "]": true, ",": true}

type parser struct {
	tokens []token
	pos    int
}

func (p *parser) lex(s string) error {
	rs := []rune(s)
	for i := 0; i < len(rs); {
		r := rs[i]
		switch {
		case unicode.IsSpace(r):
			i++
		case unicode.IsDigit(r) || r == '.' && i+1 < len(rs) && unicode.IsDigit(rs[i+1]):
			j := i
			for j < len(rs) && (unicode.IsDigit(rs[j]) || unicode.IsLetter(rs[j]) || rs[j] == '.' || rs[j] == '_' ||
				(rs[j] == '+' || rs[j] == '-') && j > i && (rs[j-1] == 'e' || rs[j-1] == 'E') && !isPrefixed(rs[i:j])) {
				j++
			}
			p.tokens = append(p.tokens, token{string(rs[i:j]), 'n'})
			i = j
		case unicode.IsLetter(r) || r == '_':
			j := i
			for j < len(rs) && (unicode.IsLetter(rs[j]) || unicode.IsDigit(rs[j]) || rs[j] == '_') {
				j++
			}
			p.tokens = append(p.tokens, token{string(rs[i:j]), 'a'})
			i = j
		default:
			op := string(r)
			if i+1 < len(rs) && (r == '*' || r == '/') && rs[i+1] == r {
				op += string(r)
			}
			if !operators[op] {
				return fmt.Errorf("not allowed: %q", op)
			}
			p.tokens = append(p.tokens, token{op, 'o'})
			i += len([]rune(op))
		}
	}
	return nil
}

// isPrefixed: 0x, 0o and 0b numbers have no exponent (0xe+1 is 0xe plus 1).
func isPrefixed(rs []rune) bool {
	return len(rs) > 1 && rs[0] == '0' && strings.ContainsRune("xXoObB", rs[1])
}

func (p *parser) peek() string {
	if p.pos < len(p.tokens) {
		return p.tokens[p.pos].text
	}
	return ""
}

func (p *parser) next() token {
	t := p.tokens[p.pos]
	p.pos++
	return t
}

func (p *parser) expect(text string) error {
	if p.peek() != text {
		return fmt.Errorf("expected %q", text)
	}
	p.pos++
	return nil
}

// expr: term (('+' | '-') term)*
func (p *parser) expr() (value, error) {
	left, err := p.term()
	for err == nil && (p.peek() == "+" || p.peek() == "-") {
		op := p.next().text
		var right value
		if right, err = p.term(); err == nil {
			left, err = binary(op, left, right)
		}
	}
	return left, err
}

// term: factor (('*' | '/' | '//' | '%') factor)*
func (p *parser) term() (value, error) {
	left, err := p.factor()
	for err == nil && (p.peek() == "*" || p.peek() == "/" || p.peek() == "//" || p.peek() == "%") {
		op := p.next().text
		var right value
		if right, err = p.factor(); err == nil {
			left, err = binary(op, left, right)
		}
	}
	return left, err
}

// factor: ('+' | '-') factor | power
func (p *parser) factor() (value, error) {
	if p.peek() == "-" || p.peek() == "+" {
		op := p.next().text
		v, err := p.factor()
		if err != nil || op == "+" {
			return v, err
		}
		switch {
		case v.seq:
			return value{}, errors.New("bad operand for unary -: a list")
		case v.isInt():
			return intValue(new(big.Int).Neg(v.i)), nil
		}
		return floatValue(-v.f), nil // -0.0 stays -0.0
	}
	return p.power()
}

// power: primary ['**' factor]
func (p *parser) power() (value, error) {
	base, err := p.primary()
	if err != nil || p.peek() != "**" {
		return base, err
	}
	p.next()
	exp, err := p.factor()
	if err != nil {
		return value{}, err
	}
	return binary("**", base, exp)
}

// primary: number | name | name '(' args ')' | '(' expr ')' | '(' items ')' | '[' items ']'
func (p *parser) primary() (value, error) {
	if p.pos >= len(p.tokens) {
		return value{}, errors.New("incomplete expression")
	}
	t := p.next()
	switch {
	case t.kind == 'n':
		return number(t.text)
	case t.kind == 'a':
		if p.peek() == "(" {
			p.next()
			args, err := p.items(")")
			if err != nil {
				return value{}, err
			}
			return call(t.text, args)
		}
		if c, ok := constants[t.text]; ok {
			return floatValue(c), nil
		}
		return value{}, fmt.Errorf("not allowed: %s", t.text)
	case t.text == "(":
		start := p.pos
		v, err := p.expr()
		if err == nil && p.peek() == ")" {
			p.next()
			return v, nil
		}
		p.pos = start // a tuple: (1, 2)
		items, err := p.items(")")
		return value{list: items, seq: true}, err
	case t.text == "[":
		items, err := p.items("]")
		return value{list: items, seq: true}, err
	}
	return value{}, fmt.Errorf("not allowed: %q", t.text)
}

// items: [expr (',' expr)* [',']] closing
func (p *parser) items(closing string) ([]value, error) {
	items := []value{}
	for p.peek() != closing {
		v, err := p.expr()
		if err != nil {
			return nil, err
		}
		items = append(items, v)
		if p.peek() != "," {
			break
		}
		p.next()
	}
	return items, p.expect(closing)
}

func number(text string) (value, error) {
	clean := strings.ReplaceAll(text, "_", "") // 1_000_000
	invalid := fmt.Errorf("invalid number %s", text)
	if isPrefixed([]rune(clean)) { // 0x1f, 0o17, 0b101
		if i, ok := new(big.Int).SetString(clean, 0); ok {
			return intValue(i), nil
		}
		return value{}, invalid
	}
	if strings.Trim(clean, "0123456789") == "" {
		i, _ := new(big.Int).SetString(clean, 10)
		return intValue(i), nil
	}
	f, err := strconv.ParseFloat(clean, 64)
	if err != nil && !errors.Is(err, strconv.ErrRange) { // 1e999 is inf, as in Python
		return value{}, invalid
	}
	return floatValue(f), nil
}

var constants = map[string]float64{"pi": math.Pi, "e": math.E, "tau": 2 * math.Pi, "inf": math.Inf(1)}

func checkSize(i *big.Int) (value, error) {
	if i.BitLen() > maxBits {
		return value{}, errors.New("result too large")
	}
	return intValue(i), nil
}

// checkFloat turns Go's NaN and infinity for finite inputs into Python's errors.
func checkFloat(f float64, inputs ...float64) (value, error) {
	for _, in := range inputs {
		if math.IsNaN(in) || math.IsInf(in, 0) {
			return floatValue(f), nil
		}
	}
	if math.IsNaN(f) {
		return value{}, errors.New("math domain error")
	}
	if math.IsInf(f, 0) {
		return value{}, errors.New("math range error")
	}
	return floatValue(f), nil
}

func binary(op string, a, b value) (value, error) {
	if a.seq || b.seq {
		return value{}, fmt.Errorf("unsupported operand for %s: a list", op)
	}
	if a.isInt() && b.isInt() {
		return intBinary(op, a.i, b.i)
	}
	x, err := a.float()
	if err != nil {
		return value{}, err
	}
	y, err := b.float()
	if err != nil {
		return value{}, err
	}
	switch op {
	case "+":
		return floatValue(x + y), nil
	case "-":
		return floatValue(x - y), nil
	case "*":
		return floatValue(x * y), nil
	case "/":
		if y == 0 {
			return value{}, errors.New("division by zero")
		}
		return floatValue(x / y), nil
	case "//", "%":
		if y == 0 {
			return value{}, errors.New("division by zero")
		}
		mod := math.Mod(x, y)
		if mod != 0 && (mod < 0) != (y < 0) {
			mod += y
		}
		if op == "%" {
			return floatValue(mod), nil
		}
		return floatValue(math.Round((x - mod) / y)), nil
	case "**":
		if math.Abs(y) > 10000 {
			return value{}, errors.New("exponent too large")
		}
		if x == 0 && y < 0 {
			return value{}, errors.New("0.0 cannot be raised to a negative power")
		}
		if x < 0 && y != math.Trunc(y) {
			return value{}, errors.New("complex result not supported")
		}
		return checkFloat(pow(x, y), x, y)
	}
	return value{}, fmt.Errorf("not allowed: %s", op)
}

// pow is x**y. With a whole exponent it's worked out exactly enough to round once, like the C
// library's pow that Python uses (math.Pow multiplies in float64 and drifts in the last digits).
func pow(x, y float64) float64 {
	if y != math.Trunc(y) || x == 0 || math.IsInf(x, 0) || math.IsNaN(x) || math.Abs(y) > 10000 {
		return math.Pow(x, y)
	}
	n := int64(math.Abs(y))
	result, base := new(big.Float).SetPrec(256).SetInt64(1), new(big.Float).SetPrec(256).SetFloat64(x)
	for ; n > 0; n >>= 1 {
		if n&1 == 1 {
			result.Mul(result, base)
		}
		base.Mul(base, base)
	}
	if y < 0 {
		result.Quo(new(big.Float).SetPrec(256).SetInt64(1), result)
	}
	f, _ := result.Float64()
	return f
}

func intBinary(op string, x, y *big.Int) (value, error) {
	switch op {
	case "+":
		return checkSize(new(big.Int).Add(x, y))
	case "-":
		return checkSize(new(big.Int).Sub(x, y))
	case "*":
		if x.BitLen()+y.BitLen() > maxBits {
			return value{}, errors.New("result too large")
		}
		return intValue(new(big.Int).Mul(x, y)), nil
	case "/":
		if y.Sign() == 0 {
			return value{}, errors.New("division by zero")
		}
		f, _ := new(big.Rat).SetFrac(x, y).Float64() // exact, then rounded once
		if math.IsInf(f, 0) {
			return value{}, errors.New("integer division result too large for a float")
		}
		return floatValue(f), nil
	case "//", "%":
		if y.Sign() == 0 {
			return value{}, errors.New("division by zero")
		}
		q, m := new(big.Int).QuoRem(x, y, new(big.Int))
		if m.Sign() != 0 && m.Sign() != y.Sign() { // round toward minus infinity, as Python does
			q.Sub(q, big.NewInt(1))
			m.Add(m, y)
		}
		if op == "%" {
			return intValue(m), nil
		}
		return intValue(q), nil
	case "**":
		if !y.IsInt64() || y.Int64() > 10000 || y.Int64() < -10000 {
			return value{}, errors.New("exponent too large")
		}
		if y.Sign() < 0 {
			return binary("**", floatValue(mustFloat(x)), floatValue(float64(y.Int64())))
		}
		if int64(x.BitLen())*y.Int64() > maxBits {
			return value{}, errors.New("result too large")
		}
		return intValue(new(big.Int).Exp(x, y, nil)), nil
	}
	return value{}, fmt.Errorf("not allowed: %s", op)
}

func mustFloat(i *big.Int) float64 {
	f, _ := new(big.Float).SetInt(i).Float64()
	return f
}

// flatten: min(1, 2) and min([1, 2]) mean the same.
func flatten(args []value) []value {
	if len(args) == 1 && args[0].seq {
		return args[0].list
	}
	return args
}

func floats(args []value) ([]float64, error) {
	out := make([]float64, len(args))
	for i, a := range args {
		f, err := a.float()
		if err != nil {
			return nil, err
		}
		out[i] = f
	}
	return out, nil
}

func wholeArg(name string, v value) (*big.Int, error) {
	if !v.isInt() {
		return nil, fmt.Errorf("%s() needs whole numbers", name)
	}
	return v.i, nil
}

func less(a, b value) (bool, error) {
	if a.isInt() && b.isInt() {
		return a.i.Cmp(b.i) < 0, nil
	}
	x, err := a.float()
	if err != nil {
		return false, err
	}
	y, err := b.float()
	return x < y, err
}

var float1 = map[string]func(float64) float64{
	"sqrt": math.Sqrt, "cbrt": math.Cbrt, "exp": math.Exp, "log2": math.Log2, "log10": math.Log10,
	"sin": math.Sin, "cos": math.Cos, "tan": math.Tan, "asin": math.Asin, "acos": math.Acos, "atan": math.Atan,
	"sinh": math.Sinh, "cosh": math.Cosh, "tanh": math.Tanh,
	"degrees": func(x float64) float64 { return x * 180 / math.Pi },
	"radians": func(x float64) float64 { return x * math.Pi / 180 },
}

func call(name string, args []value) (value, error) {
	need := func(min, max int) error {
		if len(args) < min || len(args) > max {
			return fmt.Errorf("%s() takes %d to %d arguments (%d given)", name, min, max, len(args))
		}
		return nil
	}
	if f, ok := float1[name]; ok {
		if err := need(1, 1); err != nil {
			return value{}, err
		}
		x, err := args[0].float()
		if err != nil {
			return value{}, err
		}
		return checkFloat(f(x), x)
	}
	switch name {
	case "log":
		if err := need(1, 2); err != nil {
			return value{}, err
		}
		xs, err := floats(args)
		if err != nil {
			return value{}, err
		}
		if len(xs) == 2 {
			return checkFloat(math.Log(xs[0])/math.Log(xs[1]), xs...)
		}
		return checkFloat(math.Log(xs[0]), xs[0])
	case "atan2":
		if err := need(2, 2); err != nil {
			return value{}, err
		}
		xs, err := floats(args)
		if err != nil {
			return value{}, err
		}
		return floatValue(math.Atan2(xs[0], xs[1])), nil
	case "floor", "ceil":
		if err := need(1, 1); err != nil {
			return value{}, err
		}
		if args[0].isInt() {
			return args[0], nil
		}
		x, err := args[0].float()
		if err != nil {
			return value{}, err
		}
		if math.IsInf(x, 0) || math.IsNaN(x) {
			return value{}, errors.New("cannot convert float infinity or nan to integer")
		}
		if name == "floor" {
			x = math.Floor(x)
		} else {
			x = math.Ceil(x)
		}
		i, _ := big.NewFloat(x).Int(nil)
		return intValue(i), nil
	case "factorial":
		if err := need(1, 1); err != nil {
			return value{}, err
		}
		n, err := wholeArg(name, args[0])
		if err != nil {
			return value{}, err
		}
		if n.Sign() < 0 {
			return value{}, errors.New("factorial() not defined for negative values")
		}
		if n.Cmp(big.NewInt(5000)) > 0 {
			return value{}, errors.New("argument too large")
		}
		return intValue(new(big.Int).MulRange(1, n.Int64())), nil
	case "comb", "perm":
		if err := need(1, 2); err != nil || name == "comb" && len(args) != 2 {
			return value{}, fmt.Errorf("%s() needs n and k", name)
		}
		n, err := wholeArg(name, args[0])
		if err != nil {
			return value{}, err
		}
		k := n
		if len(args) == 2 {
			if k, err = wholeArg(name, args[1]); err != nil {
				return value{}, err
			}
		}
		if n.Sign() < 0 || k.Sign() < 0 {
			return value{}, fmt.Errorf("%s() not defined for negative values", name)
		}
		if n.Cmp(big.NewInt(100000)) > 0 {
			return value{}, errors.New("argument too large")
		}
		if k.Cmp(n) > 0 {
			return intValue(new(big.Int)), nil
		}
		if name == "comb" {
			return checkSize(new(big.Int).Binomial(n.Int64(), k.Int64()))
		}
		return checkSize(new(big.Int).MulRange(n.Int64()-k.Int64()+1, n.Int64()))
	case "gcd", "lcm":
		result := big.NewInt(0)
		if name == "lcm" {
			result = big.NewInt(1)
		}
		for _, a := range args {
			n, err := wholeArg(name, a)
			if err != nil {
				return value{}, err
			}
			n = new(big.Int).Abs(n)
			if name == "gcd" {
				result.GCD(nil, nil, result, n)
				continue
			}
			if n.Sign() == 0 || result.Sign() == 0 {
				result.SetInt64(0)
				continue
			}
			g := new(big.Int).GCD(nil, nil, result, n)
			result.Mul(result, new(big.Int).Quo(n, g))
			if result.BitLen() > maxBits {
				return value{}, errors.New("result too large")
			}
		}
		return intValue(result), nil
	case "hypot":
		xs, err := floats(args)
		if err != nil {
			return value{}, err
		}
		total := 0.0
		for _, x := range xs {
			total = math.Hypot(total, x)
		}
		return floatValue(total), nil
	case "fsum":
		xs, err := floats(flatten(args))
		if err != nil {
			return value{}, err
		}
		sum := new(big.Float).SetPrec(4096)
		for _, x := range xs {
			if math.IsInf(x, 0) || math.IsNaN(x) {
				total := 0.0
				for _, y := range xs {
					total += y
				}
				return floatValue(total), nil
			}
			sum.Add(sum, big.NewFloat(x))
		}
		f, _ := sum.Float64()
		return floatValue(f), nil
	case "abs":
		if err := need(1, 1); err != nil {
			return value{}, err
		}
		if args[0].isInt() {
			return intValue(new(big.Int).Abs(args[0].i)), nil
		}
		x, err := args[0].float()
		return floatValue(math.Abs(x)), err
	case "round":
		if err := need(1, 2); err != nil {
			return value{}, err
		}
		return round(args)
	case "min", "max":
		items := flatten(args)
		if len(items) == 0 {
			return value{}, fmt.Errorf("%s() of nothing", name)
		}
		best := items[0]
		for _, v := range items[1:] {
			lower, err := less(v, best)
			if err != nil {
				return value{}, err
			}
			if higher, _ := less(best, v); name == "min" && lower || name == "max" && higher {
				best = v
			}
		}
		return best, nil
	case "sum":
		if err := need(1, 2); err != nil {
			return value{}, err
		}
		start := intValue(big.NewInt(0))
		if len(args) == 2 {
			start = args[1]
		}
		return sum(start, flatten(args[:1]))
	}
	return value{}, fmt.Errorf("not allowed: %s()", name)
}

// sum adds like Python's sum(): whole numbers exactly, then floats with Neumaier's compensation.
func sum(start value, items []value) (value, error) {
	total, i := start, 0
	for ; i < len(items) && total.isInt() && items[i].isInt(); i++ {
		total = intValue(new(big.Int).Add(total.i, items[i].i))
	}
	if i == len(items) {
		return total, nil
	}
	f, err := total.float()
	if err != nil {
		return value{}, err
	}
	c := 0.0
	for _, item := range items[i:] {
		x, err := item.float()
		if err != nil {
			return value{}, err
		}
		t := f + x
		if math.Abs(f) >= math.Abs(x) {
			c += (f - t) + x
		} else {
			c += (x - t) + f
		}
		f = t
	}
	if c != 0 && !math.IsInf(c, 0) && !math.IsNaN(c) {
		f += c
	}
	return floatValue(f), nil // Python's sum() gives inf or nan here, not an error
}

// round: round(x) is a whole number, halves to even; round(x, n) keeps x's kind.
func round(args []value) (value, error) {
	x := args[0]
	if x.seq {
		return value{}, errors.New("round() needs a number")
	}
	if len(args) == 1 {
		if x.isInt() {
			return x, nil
		}
		if math.IsInf(x.f, 0) || math.IsNaN(x.f) {
			return value{}, errors.New("cannot convert float infinity or nan to integer")
		}
		i, _ := big.NewFloat(math.RoundToEven(x.f)).Int(nil)
		return intValue(i), nil
	}
	nd, err := wholeArg("round", args[1])
	if err != nil || !nd.IsInt64() {
		return value{}, errors.New("round() needs a whole number of digits")
	}
	n := nd.Int64()
	if x.isInt() {
		if n >= 0 {
			return x, nil
		}
		p := new(big.Int).Exp(big.NewInt(10), big.NewInt(-n), nil)
		q, m := new(big.Int).DivMod(x.i, p, new(big.Int))
		twice := new(big.Int).Mul(m, big.NewInt(2))
		if c := twice.Cmp(p); c > 0 || c == 0 && q.Bit(0) == 1 {
			q.Add(q, big.NewInt(1))
		}
		return intValue(q.Mul(q, p)), nil
	}
	if n >= 0 {
		if n > 300 {
			return x, nil
		}
		f, _ := strconv.ParseFloat(strconv.FormatFloat(x.f, 'f', int(n), 64), 64) // correctly rounded
		return floatValue(f), nil
	}
	p := math.Pow(10, float64(-n))
	return floatValue(math.RoundToEven(x.f/p) * p), nil
}
