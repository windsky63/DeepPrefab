using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Web.Script.Serialization;
using Autodesk.Navisworks.Api;
using Autodesk.Navisworks.Api.Plugins;

[Plugin("PrefabReview", "CDXX", DisplayName="Prefab split review")]
public class PrefabReview : AddInPlugin {
    static int errors,hidden,visited,emptyGeometry;
    static string Norm(string s) { return (s??"").Replace(" ","").Trim(); }
    static string Get(Dictionary<string,string> p,string key) { string v;return p.TryGetValue(key,out v)?v:""; }
    static string Coord(string s) {
        try { var a=s.Trim('(',')').Split(','); if(a.Length!=3)return "";
            return string.Join(",",a.Select(x=>Math.Round(double.Parse(x,System.Globalization.CultureInfo.InvariantCulture)).ToString(System.Globalization.CultureInfo.InvariantCulture)).ToArray());
        }catch{return "";}
    }
    static HashSet<string> Names=new HashSet<string>(new []{"管线号","焊点坐标","焊点编号","元件编号","元件1编号","元件2编号","材料编码","元件坐标","连接焊口编号","材料唯一码","UCI","GUID","UID"});
    static Dictionary<string,string> Props(ModelItem item) {
        var result=new Dictionary<string,string>();
        foreach(var category in item.PropertyCategories)foreach(var prop in category.Properties) {
            string name=Norm(prop.DisplayName);if(!Names.Contains(name))continue;
            try {var value=prop.Value;result[name]=value.IsNamedConstant?value.ToNamedConstant().DisplayName:
                value.IsIdentifierString?value.ToIdentifierString():value.IsDisplayString?value.ToDisplayString():value.ToString();}
            catch{errors++;}
        }
        return result;
    }
    class Node {public ModelItem Item;public string Line,Path;public Dictionary<string,string> Values;}
    static IEnumerable<Node> Nodes() {
        int modelIndex=0;
        foreach(var model in Application.ActiveDocument.Models) {
            var stack=new Stack<Tuple<ModelItem,string,string>>();stack.Push(Tuple.Create(model.RootItem,"",(modelIndex++).ToString()));
            while(stack.Count>0) {
                var entry=stack.Pop();visited++;var item=entry.Item1;
                if(item.IsHidden){hidden++;continue;}
                var props=Props(item);string line=entry.Item2;
                if(props.ContainsKey("管线号"))line=Norm(props["管线号"]);
                yield return new Node{Item=item,Line=line,Path=entry.Item3,Values=props};
                int n=0;foreach(var child in item.Children)stack.Push(Tuple.Create(child,line,entry.Item3+"/"+(n++).ToString()));
            }
        }
    }
    static string Group(Node node,Dictionary<string,Dictionary<string,string>> plan) {
        string value;
        if(node.Values.ContainsKey("焊点坐标")) {
            string group=plan["welds"].TryGetValue(node.Line+"\t"+Coord(Get(node.Values,"焊点坐标")),out value)?value:"UNMATCHED";
            if(node.Values.ContainsKey("焊点编号") && plan["ids"].TryGetValue(node.Line+"\t"+Norm(Get(node.Values,"焊点编号")),out value) && group!="UNMATCHED" && group!=value)group="AMBIGUOUS";
            return group;
        }
        if(node.Values.ContainsKey("元件编号")) {
            if(plan.ContainsKey("node_materials")) {
                string signature=node.Line+"\t"+Norm(Get(node.Values,"元件编号"));
                if(!plan["node_signatures"].ContainsKey(node.Path) || plan["node_signatures"][node.Path]!=signature)
                    throw new Exception("Model node identity changed at "+node.Path);
                return plan["node_materials"].TryGetValue(node.Path,out value)?value:"UNMATCHED";
            }
            return plan["materials"].TryGetValue(node.Line+"\t"+Norm(Get(node.Values,"元件编号")),out value)?value:"UNMATCHED";
        }
        return null;
    }
    static IEnumerable<ModelItem> OwnedGeometry(ModelItem root) {
        var stack=new Stack<ModelItem>();stack.Push(root);
        while(stack.Count>0) {
            var item=stack.Pop();if(item.IsHidden)continue;
            if(item!=root) {var props=Props(item);if(props.ContainsKey("元件编号") || props.ContainsKey("焊点坐标"))continue;}
            if(item.HasGeometry) {
                // Navisworks can report HasGeometry on an empty geometry container.
                // Its PermanentColor is black even though it renders no primitives.
                if(item.Geometry.PrimitiveCount>0 || item.Geometry.FragmentCount>0)yield return item;
                else emptyGeometry++;
            }
            foreach(var child in item.Children)stack.Push(child);
        }
    }
    static double[] Box(ModelItem item) {
        var b=item.BoundingBox();return b.IsEmpty?null:new[]{b.Min.X,b.Min.Y,b.Min.Z,b.Max.X,b.Max.Y,b.Max.Z};
    }
    static double BoxDifference(double[] a,double[] b) {
        if(a==null || b==null)return a==b?0:double.MaxValue;
        return a.Zip(b,(x,y)=>Math.Abs(x-y)).Max();
    }
    static double[] XYZ(string text) {
        try {var p=text.Trim('(',')').Split(',').Select(x=>double.Parse(x,System.Globalization.CultureInfo.InvariantCulture)).ToArray();return p.Length==3?p:null;}catch{return null;}
    }
    static bool IsMarkerGeometry(ModelItem item) {
        // These are descendants of a confirmed Weld annotation, not material bodies.
        // Leader/text geometry need not be centered on the weld itself.
        return item.Geometry.PrimitiveCount>0 || item.Geometry.FragmentCount>0;
    }
    public class MarkerRecord {
        public string owner_path;public int geometry_ordinal;public double[] before_bounds;public double[] expected_bounds;
    }
    static double SceneMillimeterScale(List<Node> field) {
        var candidates=new List<double>{1,.001,1.0/304.8};
        try{candidates.Add(UnitConversion.ScaleFactor(Units.Millimeters,Application.ActiveDocument.Units));}catch{}
        double best=0,bestScore=double.MaxValue;
        foreach(double scale in candidates.Distinct()) {
            var scores=new List<double>();
            foreach(var n in field.Take(10)) {
                var p=XYZ(Get(n.Values,"焊点坐标"));if(p==null)continue;double own=double.MaxValue;
                foreach(var item in OwnedGeometry(n.Item).Where(IsMarkerGeometry)) {
                    var b=Box(item);if(b==null)continue;
                    double diagonal=Math.Sqrt(Enumerable.Range(0,3).Sum(i=>(b[i+3]-b[i])*(b[i+3]-b[i])));
                    double distance=Math.Sqrt(Enumerable.Range(0,3).Sum(i=>Math.Pow(Math.Max(b[i]-p[i]*scale,Math.Max(0,p[i]*scale-b[i+3])),2)));
                    own=Math.Min(own,distance/Math.Max(diagonal,scale*.001));
                }
                if(own<double.MaxValue)scores.Add(own);
            }
            if(scores.Count>0) {scores.Sort();double score=scores[scores.Count/2];if(score<bestScore){bestScore=score;best=scale;}}
        }
        if(best==0 || bestScore>10)throw new Exception("Cannot calibrate field-marker coordinates; score="+bestScore+", field nodes="+field.Count);
        return best;
    }
    static List<MarkerRecord> EnlargeMarkers(List<Node> roots,Dictionary<string,Dictionary<string,string>> plan,out double unitScale,out int fieldRoots) {
        var field=roots.Where(n=>n.Values.ContainsKey("焊点坐标") && Group(n,plan)=="F").ToList();
        fieldRoots=field.Count;double localScale=SceneMillimeterScale(field);unitScale=localScale;
        double factor=double.Parse(plan["options"]["site_marker_scale"],System.Globalization.CultureInfo.InvariantCulture);
        if(factor<1 || factor>4)throw new Exception("Invalid display-only marker scale");
        if(factor==1)return new List<MarkerRecord>(); // Keep the base model's weld symbols unchanged.
        var records=new List<MarkerRecord>();var doc=Application.ActiveDocument;
        foreach(var n in field) {
            var point=XYZ(Get(n.Values,"焊点坐标"));if(point==null)continue;
            var center=point.Select(x=>x*localScale).ToArray();int ordinal=-1;
            foreach(var item in OwnedGeometry(n.Item)) {
                ordinal++;if(!IsMarkerGeometry(item))continue;var b=Box(item);if(b==null)continue;
                double diagonal=Math.Sqrt(Enumerable.Range(0,3).Sum(i=>(b[i+3]-b[i])*(b[i+3]-b[i])));
                double distance=Math.Sqrt(Enumerable.Range(0,3).Sum(i=>Math.Pow((b[i]+b[i+3])/2-center[i],2)));
                var matrix=new Matrix3(factor,0,0,0,factor,0,0,0,factor);
                var translation=new Vector3D((1-factor)*center[0],(1-factor)*center[1],(1-factor)*center[2]);
                doc.Models.OverridePermanentTransform(new[]{item},new Transform3D(matrix,translation),false);
                var expected=Enumerable.Range(0,6).Select(i=>center[i%3]+factor*(b[i]-center[i%3])).ToArray();
                records.Add(new MarkerRecord{owner_path=n.Path,geometry_ordinal=ordinal,before_bounds=b,expected_bounds=expected});
            }
        }
        if(records.Count==0)throw new Exception("No field-weld display symbols could be enlarged safely");
        return records;
    }
    static int BuildSpoolSets(List<Node> roots,Dictionary<string,Dictionary<string,string>> plan) {
        var spools=new Dictionary<string,List<Node>>();var field=new List<ModelItem>();var install=new List<ModelItem>();var other=new List<ModelItem>();
        foreach(var n in roots) {
            string group=Group(n,plan),spool=null,value;bool weld=n.Values.ContainsKey("焊点坐标");
            if(weld && group=="S" && plan["weld_spools"].TryGetValue(n.Line+"\t"+Coord(Get(n.Values,"焊点坐标")),out value))spool=value;
            if(!weld && group!="INSTALL" && group!="UNMATCHED" && group!="AMBIGUOUS")spool=group;
            if(spool!=null){if(!spools.ContainsKey(spool))spools[spool]=new List<Node>();spools[spool].Add(n);}
            if(weld && group=="F")field.Add(n.Item);
            if(!weld && group=="INSTALL")install.Add(n.Item);
            if(group=="UNMATCHED" || group=="AMBIGUOUS")other.Add(n.Item);
        }
        var root=new FolderItem{DisplayName="预制段（奇绿偶蓝·已匹配）"};var folders=new Dictionary<string,FolderItem>();
        foreach(var pair in spools.OrderBy(p=>p.Key)) {
            string line=pair.Value.GroupBy(n=>n.Line).OrderByDescending(g=>g.Count()).ThenBy(g=>g.Key).First().Key;
            if(!folders.ContainsKey(line)){folders[line]=new FolderItem{DisplayName=line};root.Children.Add(folders[line]);}
            var members=new ModelItemCollection();members.AddRange(pair.Value.Select(n=>n.Item));
            folders[line].Children.Add(new SelectionSet(members){DisplayName=pair.Key.Split('/').Last()+"（"+pair.Value.Count+"对象）"});
        }
        var sets=Application.ActiveDocument.SelectionSets;sets.AddCopy(root);
        foreach(var pair in new[]{Tuple.Create("现场焊口（红色边界）",field),Tuple.Create("现场安装元件（红色）",install),Tuple.Create("其他与待核对（灰色）",other)}) {
            var members=new ModelItemCollection();members.AddRange(pair.Item2);sets.AddCopy(new SelectionSet(members){DisplayName=pair.Item1});
        }
        return spools.Count;
    }
    static int CountSets(GroupItem group) {return group.Children.Sum(item=>item.IsGroup?CountSets((GroupItem)item):item is SelectionSet?1:0);}
    public override int Execute(params string[] args) {
        try { return ExecuteCore(args); }
        catch(Exception error) {
            if(args.Length>1)File.WriteAllText(Path.Combine(args[1],"plugin_error.txt"),error.ToString());
            throw;
        }
    }
    int ExecuteCore(string[] args) {
        errors=hidden=visited=emptyGeometry=0;
        var serializer=new JavaScriptSerializer();serializer.MaxJsonLength=int.MaxValue;
        if(args.Length==3 && args[2]=="inventory") {
            var components=new List<object>();var welds=new List<object>();var bodies=new Dictionary<string,double[]>();
            foreach(var n in Nodes()) {
                var p=n.Values;
                if(p.ContainsKey("焊点坐标"))welds.Add(new {line=n.Line,point=Get(p,"焊点坐标"),identifier=Get(p,"焊点编号"),side1=Get(p,"元件1编号"),side2=Get(p,"元件2编号")});
                else if(p.ContainsKey("元件编号")) {
                    components.Add(new {path=n.Path,line=n.Line,identifier=Get(p,"元件编号"),code=Get(p,"材料编码"),point=Get(p,"元件坐标"),
                        ucis=new[]{Get(p,"材料唯一码"),Get(p,"UCI"),Get(p,"GUID"),Get(p,"UID")},weld_ids=Get(p,"连接焊口编号").Split(','),kind=n.Item.DisplayName});
                    bodies[n.Path]=Box(n.Item);
                }
            }
            File.WriteAllText(Path.Combine(args[1],"model_identity_index.json"),serializer.Serialize(new {components=components,welds=welds}));
            File.WriteAllText(Path.Combine(args[1],"component_bounds_before.json"),serializer.Serialize(bodies));
            File.WriteAllText(Path.Combine(args[1],"model_inventory_report.json"),serializer.Serialize(new {visited=visited,property_errors=errors,hidden_skipped_roots=hidden,component_nodes=components.Count,weld_nodes=welds.Count}));
            if(errors>0)throw new Exception("Model inventory property read errors");
            return 0;
        }
        var plan=serializer.Deserialize<Dictionary<string,Dictionary<string,string>>>(File.ReadAllText(args[0]));
        var palette=plan["colors"];
        if(args.Length==3 && args[2]=="verify") {
            int red=0,green=0,geometry=0,componentRed=0,componentGreen=0,componentBlue=0,componentErrors=0,componentNodes=0;
            int bodyErrors=0,markerErrors=0,nonPalette=0;double bodyDrift=0;
            var bodyBefore=serializer.Deserialize<Dictionary<string,double[]>>(File.ReadAllText(Path.Combine(args[1],"component_bounds_before.json")));
            var view=serializer.Deserialize<Dictionary<string,object>>(File.ReadAllText(Path.Combine(args[1],"view_report.json")));
            double sceneScale=Convert.ToDouble(view["millimeter_to_api_scale"]);
            var markers=serializer.Deserialize<List<MarkerRecord>>(File.ReadAllText(Path.Combine(args[1],"site_marker_records.json"))).GroupBy(m=>m.owner_path).ToDictionary(g=>g.Key,g=>g.ToList());
            var rgbValues=palette.Values.Distinct().Select(v=>v.Split(',').Select(x=>double.Parse(x,System.Globalization.CultureInfo.InvariantCulture)).ToArray()).ToList();
            var mismatchSamples=new List<object>();
            foreach(var n in Nodes()) {
                if(n.Item.HasGeometry){geometry++;var c=n.Item.Geometry.PermanentColor;
                    if(Math.Abs(c.R-1)<.01 && Math.Abs(c.G-.08)<.01 && Math.Abs(c.B-.08)<.01)red++;
                    if(Math.Abs(c.R-.10)<.01 && Math.Abs(c.G-.90)<.01 && Math.Abs(c.B-.20)<.01)green++;
                    if((n.Item.Geometry.PrimitiveCount>0 || n.Item.Geometry.FragmentCount>0) && !rgbValues.Any(v=>Math.Abs(c.R-v[0])<.01 && Math.Abs(c.G-v[1])<.01 && Math.Abs(c.B-v[2])<.01))nonPalette++;
                }
                if(markers.ContainsKey(n.Path)) {
                    var pieces=OwnedGeometry(n.Item).ToArray();
                    foreach(var marker in markers[n.Path])if(marker.geometry_ordinal>=pieces.Length || BoxDifference(Box(pieces[marker.geometry_ordinal]),marker.expected_bounds)>sceneScale*.025)markerErrors++;
                }
                if(!n.Values.ContainsKey("元件编号") || n.Values.ContainsKey("焊点坐标"))continue;
                double drift=BoxDifference(Box(n.Item),bodyBefore[n.Path])/sceneScale;bodyDrift=Math.Max(bodyDrift,drift);if(drift>.025)bodyErrors++;
                componentNodes++;string group=Group(n,plan);var expected=palette[group].Split(',').Select(x=>double.Parse(x,System.Globalization.CultureInfo.InvariantCulture)).ToArray();
                foreach(var item in OwnedGeometry(n.Item)) {
                    var actual=item.Geometry.PermanentColor;
                    if(Math.Abs(actual.R-expected[0])>.01 || Math.Abs(actual.G-expected[1])>.01 || Math.Abs(actual.B-expected[2])>.01) {
                        componentErrors++;
                        if(mismatchSamples.Count<120) {
                            var flags=new Dictionary<string,string>();
                            foreach(var category in item.PropertyCategories)if(category.DisplayName=="几何图形")foreach(var prop in category.Properties)flags[prop.DisplayName]=prop.Value.ToString();
                            mismatchSamples.Add(new {path=n.Path,line=n.Line,identifier=Get(n.Values,"元件编号"),group=group,owner=n.Item.DisplayName,geometry_node=item.DisplayName,
                                expected=expected,actual=new[]{actual.R,actual.G,actual.B},geometry_flags=flags});
                        }
                    }
                    if(group=="INSTALL")componentRed++;
                    else if(group!="UNMATCHED" && group!="AMBIGUOUS") {
                        if(Math.Abs(expected[2]-1)<.01 && Math.Abs(expected[1]-.40)<.01)componentBlue++;
                        else if(Math.Abs(expected[1]-.90)<.01)componentGreen++;
                    }
                }
            }
            var savedFolder=Application.ActiveDocument.SelectionSets.Value.OfType<GroupItem>().Single(g=>g.DisplayName=="预制段（奇绿偶蓝·已匹配）");
            int savedSets=CountSets(savedFolder);
            File.WriteAllText(Path.Combine(args[1],"save_verification.json"),serializer.Serialize(new {reopened_nwd=true,geometry=geometry,red_geometry=red,green_geometry=green,explicit_hidden_nodes=hidden,
                component_nodes=componentNodes,component_red_geometry=componentRed,component_green_geometry=componentGreen,component_blue_geometry=componentBlue,
                empty_geometry_containers_skipped=emptyGeometry,component_color_mismatches=componentErrors,
                non_palette_geometry=nonPalette,component_bounds_mismatches=bodyErrors,max_component_bounds_drift_mm=bodyDrift,
                marker_bounds_mismatches=markerErrors,prefab_selection_sets_saved=savedSets,palette_colour_count=rgbValues.Count,view_scheme=plan["options"]["view_scheme"]}));
            File.WriteAllText(Path.Combine(args[1],"color_mismatch_samples.json"),serializer.Serialize(mismatchSamples));
            if(red==0 || green==0 || componentErrors>0 || nonPalette>0 || bodyErrors>0 || markerErrors>0 || savedSets!=Convert.ToInt32(view["prefab_selection_sets"]))throw new Exception("Saved parity-color model verification failed");
            var nativePath=Path.Combine(args[1],"native_report.json");
            if(File.Exists(nativePath)) {
                var previous=serializer.Deserialize<Dictionary<string,object>>(File.ReadAllText(nativePath));
                if(Convert.ToInt32(previous["hidden_skipped_roots"])!=hidden)throw new Exception("Saved model did not preserve reviewed hidden roots");
            }
            if(plan.ContainsKey("node_materials") && (componentRed==0 || componentGreen+componentBlue==0))throw new Exception("Source review lacks expected installation/prefab component geometry");
            return 0;
        }
        var doc=Application.ActiveDocument;
        var selections=new List<Tuple<int,string,ModelItem>>();var rows=new List<string>{"kind\tline\tidentifier\tgroup\tnode\tpath"};
        var roots=new List<Node>();int matched=0,componentMatched=0;
        foreach(var n in Nodes()) {
            string group=Group(n,plan);if(group==null)continue;
            roots.Add(n);
            bool weld=n.Values.ContainsKey("焊点坐标");string kind=weld?"weld":"component";
            string id=weld?Coord(Get(n.Values,"焊点坐标")):Norm(Get(n.Values,"元件编号"));
            if(weld && (group=="S" || group=="F"))matched++;
            if(!weld && group!="UNMATCHED" && group!="AMBIGUOUS")componentMatched++;
            selections.Add(Tuple.Create(n.Path.Count(c=>c=='/'),group,n.Item));
            rows.Add(kind+"\t"+n.Line+"\t"+id+"\t"+group+"\t"+n.Item.DisplayName+"\t"+n.Path);
        }
        List<MarkerRecord> markerRecords;double mmScale;int fieldRoots,setCount;
        using(var transaction=doc.BeginTransaction("奇偶预制段与现场口显示")) {
            doc.Models.ResetAllPermanentMaterials();
            doc.Models.OverridePermanentColor(doc.Models.Select(m=>m.RootItem),new Color(.85,.85,.85));
            // Parent first, then deeper owners; no ancestor may overwrite a child color.
            foreach(var depth in selections.GroupBy(x=>x.Item1).OrderBy(x=>x.Key))foreach(var batch in depth.GroupBy(x=>palette[x.Item2])) {
                var c=batch.Key.Split(',').Select(x=>double.Parse(x,System.Globalization.CultureInfo.InvariantCulture)).ToArray();
                doc.Models.OverridePermanentColor(batch.Select(x=>x.Item3),new Color(c[0],c[1],c[2]));
            }
            markerRecords=EnlargeMarkers(roots,plan,out mmScale,out fieldRoots);
            setCount=BuildSpoolSets(roots,plan);
            transaction.Commit();
        }
        File.WriteAllText(Path.Combine(args[1],"site_marker_records.json"),serializer.Serialize(markerRecords));
        File.WriteAllText(Path.Combine(args[1],"view_report.json"),serializer.Serialize(new {scheme=plan["options"]["view_scheme"],millimeter_to_api_scale=mmScale,
            field_weld_nodes=fieldRoots,field_markers_enlarged=markerRecords.Select(m=>m.owner_path).Distinct().Count(),
            marker_geometry_parts_enlarged=markerRecords.Count,marker_scale=double.Parse(plan["options"]["site_marker_scale"],System.Globalization.CultureInfo.InvariantCulture),prefab_selection_sets=setCount,
            selection_set_folder="预制段（奇绿偶蓝·已匹配）",selection_sets_include_verified_matches_only=true,physical_material_geometry_changed=false}));
        File.WriteAllLines(Path.Combine(args[1],"model_matches.tsv"),rows,System.Text.Encoding.UTF8);
        File.WriteAllText(Path.Combine(args[1],"native_report.json"),serializer.Serialize(new {visited=visited,property_errors=errors,matched_weld_nodes=matched,matched_component_nodes=componentMatched,hidden_skipped_roots=hidden}));
        if(matched==0 || (plan.ContainsKey("node_materials") && componentMatched==0))throw new Exception("No verified weld/component matches; refusing to save");
        doc.SaveFile(Path.Combine(args[1],"213-colored.nwd"));return 0;
    }
}
