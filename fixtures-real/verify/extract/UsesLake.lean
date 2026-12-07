import Lake.Util.Casing
import ImportGraph.Util.CurrentModule

def platformName : String := Lake.toUpperCamelCaseString "dev_platform"
def currentModule : IO Lean.Name := ImportGraph.getCurrentModule
