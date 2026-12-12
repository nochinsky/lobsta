package tools

import (
	"strings"
	"testing"
)

func eval(t *testing.T, expression string) string {
	t.Helper()
	v, err := Evaluate(expression)
	if err != nil {
		t.Fatalf("%s: %v", expression, err)
	}
	s, err := v.repr()
	if err != nil {
		t.Fatalf("%s: %v", expression, err)
	}
	return s
}

func TestCalcMatchesPython(t *testing.T) {
	for _, c := range []struct{ in, want string }{ // what Python prints for each
		{"2 + 3 * 4", "14"},
		{"factorial(10) // 7", "518400"},
		{"18450 * 23.7 / 100", "4372.65"},
		{"5000 * (1 + 0.042/12) ** (12*7)", "6705.476695898232"},
		{"1.1 ** 10", "2.5937424601000023"},
		{"0.5 ** -3", "8.0"},
		{"1e-300 ** 2", "0.0"},
		{"round(5000 * (1 + 0.042/12) ** (12*7), 2)", "6705.48"},
		{"7 / 2", "3.5"},
		{"6 / 3", "2.0"},
		{"-7 // 2", "-4"},
		{"-7 % 3", "2"},
		{"7 % -3", "-2"},
		{"-7.5 // 2", "-4.0"},
		{"-2 ** 2", "-4"},
		{"2 ** -1", "0.5"},
		{"2 ** 100", "1267650600228229401496703205376"},
		{"1e16", "1e+16"},
		{"123456789.0", "123456789.0"},
		{"0.0001", "0.0001"},
		{"0.00001", "1e-05"},
		{"0.1 + 0.2", "0.30000000000000004"},
		{"1_000_000 + 0x10", "1000016"},
		{"round(2.5)", "2"},
		{"round(3.5)", "4"},
		{"round(1234, -2)", "1200"},
		{"abs(-3)", "3"},
		{"max(1, 2.5, 2)", "2.5"},
		{"min([4, 2, 8])", "2"},
		{"sum([1, 2, 3])", "6"},
		{"sum([1, 2.5])", "3.5"},
		{"floor(2.7) + ceil(2.1)", "5"},
		{"comb(5, 2) + perm(5, 2)", "30"},
		{"gcd(12, 18) + lcm(4, 6)", "18"},
		{"hypot(3, 4)", "5.0"},
		{"fsum([0.1] * 10)", ""}, // a list times a number: not supported (empty want: error expected)
		{"pi", "3.141592653589793"},
		{"log(8, 2)", "3.0"},
		{"[1, 2.0]", "[1, 2.0]"},
		{"(1, 2)", "[1, 2]"},
		{"-0.0", "-0.0"},
		{"sum([0.1, 0.2, 0.3])", "0.6"},
		{"sum([1e16, 1.0, -1e16])", "1.0"},
		{"10 ** 400 / 7", ""},
	} {
		v, err := Evaluate(c.in)
		if c.want == "" {
			if err == nil {
				t.Errorf("%s: no error", c.in)
			}
			continue
		}
		if err != nil {
			t.Errorf("%s: %v", c.in, err)
			continue
		}
		if got, _ := v.repr(); got != c.want {
			t.Errorf("%s = %s, want %s", c.in, got, c.want)
		}
	}
	if got := eval(t, "sqrt(2) * log(10)"); !strings.HasPrefix(got, "3.2563") {
		t.Errorf("sqrt(2) * log(10) = %s", got)
	}
}

func TestCalcRejectsCode(t *testing.T) {
	for _, bad := range []string{"__import__('os')", "open('x')", "(1).__class__", "9 ** 99999", "[x for x in range(9)]",
		"1 / 0", "sqrt(-1)", "factorial(100000)", "exp(1000)", "(-8) ** 0.5", "2 ** 10000 ** 2", "", "1 +", "x"} {
		if _, err := Evaluate(bad); err == nil {
			t.Errorf("%q: no error", bad)
		}
	}
}

func TestCalcTool(t *testing.T) {
	if got := Call(Set{Calc()}, "calc", `{"expression": "6*7"}`, nil); got != "42" {
		t.Errorf("got %q", got)
	}
	if got := Call(Set{Calc()}, "calc", `{"expression": "1/0"}`, nil); got != "Error: division by zero" {
		t.Errorf("got %q", got)
	}
}
