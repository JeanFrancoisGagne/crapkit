// Gap: an expression-bodied member whose body is a switch expression. Hand:
// Sign has ccn_std 3 (two arms, the `_` arm is the default) and ccn_mod 2;
// Twice beside it is ccn 1. Stock lizard 1.24.0 lists its *global*
// pseudo-function among the functions.
public class GapSwitchMember
{
    int Sign(int x) => x switch
    {
        > 0 => 1,
        < 0 => -1,
        _ => 0,
    };

    int Twice(int x)
    {
        return x * 2;
    }
}
