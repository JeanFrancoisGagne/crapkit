// Gap: a switch expression inside a block-bodied method. Hand: Name has
// ccn_std 4 (three arms, `_` the default) and ccn_mod 2; stock lizard 1.24.0
// counts no arm.
public class GapSwitchInBlock
{
    string Name(int n)
    {
        var name = n switch
        {
            1 => "one",
            2 => "two",
            3 => "three",
            _ => "many",
        };
        return name;
    }
}
